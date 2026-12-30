"""Deposit orchestration and webhook processing.

The rule this module exists to enforce: **only the provider can mark a payment
successful.** Nothing the browser sends moves a payment forward. A deposit
becomes money in a wallet through exactly one path - a signature-verified
webhook, or our own outbound `fetch_charge` during reconciliation.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.audit.models import SuspicionLevel, SuspiciousActivity
from apps.audit.services import flag, record_audit
from apps.common.errors import (
    InvalidStateTransition,
    LimitExceeded,
    NotFound,
    ProviderError,
    ServiceUnavailable,
    ValidationFailed,
)
from apps.common.ids import payment_reference
from apps.common.logging import mask_phone, redact_mapping
from apps.common.money import format_ghs, quantize
from apps.payments.base import ChargeStatus
from apps.payments.models import (
    AWAITING_PAYMENT_STATUSES,
    TERMINAL_PAYMENT_STATUSES,
    Payment,
    PaymentStatus,
    PaymentWebhookEvent,
)
from apps.payments.registry import get_payment_provider
from apps.wallet.services import credit_deposit, get_or_create_wallet, lock_wallet

logger = logging.getLogger("verifygh.payments")

_CHARGE_TO_PAYMENT = {
    ChargeStatus.PENDING: PaymentStatus.PENDING,
    ChargeStatus.PROCESSING: PaymentStatus.PROCESSING,
    ChargeStatus.OTP_REQUIRED: PaymentStatus.OTP_REQUIRED,
    ChargeStatus.PHONE_AUTH_REQUIRED: PaymentStatus.PHONE_AUTH,
    ChargeStatus.SUCCESS: PaymentStatus.SUCCESS,
    ChargeStatus.FAILED: PaymentStatus.FAILED,
    ChargeStatus.CANCELLED: PaymentStatus.CANCELLED,
    ChargeStatus.EXPIRED: PaymentStatus.EXPIRED,
}

#: How many one-time codes may be tried for one payment.
#:
#: A six-digit code is a million guesses in theory and far fewer in practice, so
#: the reference alone must not be a brute-force oracle. Three is enough for a
#: mistyped code and nowhere near enough to search.
MAX_OTP_ATTEMPTS = 3

#: Stored for verified callbacks we could not parse. Kept visible as
#: unprocessed, but never auto-replayed - parsing it again would fail again.
UNPARSED_EVENT_TYPE = "unparsed"

# Headers worth keeping for a dispute. Everything else is dropped, so we never
# warehouse a provider's auth headers.
_KEPT_HEADERS = {
    "content-type", "user-agent", "x-forwarded-for", "x-request-id",
    "x-paystack-signature", "x-mock-signature", "x-sendi-signature", "mojopay-signature",
}


# ---------------------------------------------------------------------------
# Initiating a deposit
# ---------------------------------------------------------------------------


def deposits_blocked_reason() -> str:
    """Why top-ups are closed right now, or "" when they are open.

    Money in is only safe when money can also be spent. A wallet the user cannot
    buy with and cannot withdraw from is, from their side, money we took and
    kept - so the catalogue being empty has to close the till, not just empty
    the shelves.
    """
    from django.conf import settings as django_settings

    from apps.common import maintenance

    # Before the catalogue check, which can be switched off: a pause staff
    # asked for closes the till whatever the catalogue says.
    if notice := maintenance.deposits_notice():
        return notice

    if not django_settings.VERIFYGH["REQUIRE_CATALOG_FOR_DEPOSIT"]:
        return ""

    from apps.catalog.services import marketplace_readiness

    readiness = marketplace_readiness()
    if readiness["ready"]:
        return ""

    # One message whatever the cause. Which of the three preconditions failed is
    # an operational detail: a customer can do nothing with "no exchange rate",
    # and it advertises how the platform is wired.
    logger.warning("deposits_blocked", extra=dict(readiness))
    return (
        "Top-ups are paused while we restock verification numbers. "
        "Your existing balance is safe and is not affected."
    )


def initiate_deposit(*, user, amount, phone: str, network: str, request=None,
                     network_source: str = "", detected_network: str = "") -> Payment:
    amount = quantize(amount)
    wallet = get_or_create_wallet(user)

    # Checked first, before the amount is even validated: there is no useful
    # deposit into a marketplace with nothing in it, so the amount is moot.
    blocked = deposits_blocked_reason()
    if blocked:
        raise ServiceUnavailable(blocked, code="DEPOSITS_PAUSED")

    # As for purchases and manual top-ups: money goes only into a wallet whose
    # owner we can reach, and who can then spend it.
    if (settings.VERIFYGH.get("REQUIRE_EMAIL_VERIFICATION_FOR_DEPOSIT", True)
            and not user.is_email_verified):
        from apps.common.errors import EmailNotVerified

        raise EmailNotVerified("Verify your email address before adding funds.")

    minimum = quantize(settings.VERIFYGH["MIN_DEPOSIT"])
    maximum = quantize(settings.VERIFYGH["MAX_DEPOSIT"])
    balance_cap = quantize(settings.VERIFYGH["MAX_WALLET_BALANCE"])

    if amount < minimum:
        raise ValidationFailed(f"The minimum deposit is {format_ghs(minimum)}.")
    if amount > maximum:
        raise ValidationFailed(f"The maximum single deposit is {format_ghs(maximum)}.")
    if wallet.balance + amount > balance_cap:
        raise LimitExceeded(
            f"That would take your balance above the {format_ghs(balance_cap)} limit.",
            code="WALLET_CAP_EXCEEDED",
        )

    from apps.payments.fraud import screen_deposit

    screen_deposit(user=user, amount=amount, phone=phone, request=request)

    provider = get_payment_provider()

    # A hosted checkout still open for this amount: send the customer back to
    # it rather than starting another (9 Oct: retries piled up three unfinished
    # SENDI checkouts in three minutes, blocking the fourth and raising a flag).
    reopened = _open_checkout(user, provider, amount)
    if reopened is not None:
        return reopened

    _check_pending_deposits(user)

    reference = payment_reference()
    ttl_minutes = settings.VERIFYGH["PAYMENT_TTL_MINUTES"]

    with transaction.atomic():
        # The limits again under the wallet lock: deposits started together
        # each passed the checks above and all got through (A-12).
        locked = lock_wallet(wallet)
        if _pending_deposit_count(user) >= MAX_PENDING_DEPOSITS:
            raise _too_many_pending()
        _check_phone_limit(user, phone)
        if locked.balance + amount > balance_cap:
            raise LimitExceeded(
                f"That would take your balance above the {format_ghs(balance_cap)} limit.",
                code="WALLET_CAP_EXCEEDED",
            )
        payment = Payment.objects.create(
            user=user,
            reference=reference,
            provider=provider.key,
            amount=amount,
            currency="GHS",
            phone=phone,
            network=network,
            status=PaymentStatus.PENDING,
            expires_at=timezone.now() + timedelta(minutes=ttl_minutes),
            ip_address=getattr(request, "client_ip", None) or None,
            metadata={
                "user_agent": (request.META.get("HTTP_USER_AGENT", "")[:200] if request else ""),
                # How the network was decided, and what the prefix alone would have
                # said. Previously the prefix silently replaced the customer's choice
                # and left no trace of it, so a ported number that failed looked
                # identical to one the customer had chosen correctly.
                "network_source": network_source or "unknown",
                "prefix_network": detected_network,
            },
        )

    try:
        charge = provider.initiate_charge(
            amount=amount,
            currency="GHS",
            phone=phone,
            network=network,
            reference=reference,
            email=user.email,
            metadata={"user_id": str(user.id), "reference": reference},
        )
    except ProviderError:
        payment.status = PaymentStatus.FAILED
        payment.failure_reason = "We could not start the payment. Please try again."
        payment.completed_at = timezone.now()
        payment.save(update_fields=["status", "failure_reason", "completed_at", "updated_at"])
        logger.warning("deposit_initiation_failed", extra={"reference": reference})
        raise

    _note_provider_status(payment, charge, initial=True)
    logger.info(
        "deposit_charge_created",
        extra={
            "reference": reference,
            "provider": provider.key,
            "network": network,
            # The suffix is enough to find the payment; the full number is not
            # needed in a log and is not written there.
            "phone_suffix": phone[-4:],
            "provider_status": str((charge.raw or {}).get("status", ""))[:40],
        },
    )
    payment.provider_reference = charge.provider_reference
    payment.instructions = charge.instructions[:255]
    payment.status = _CHARGE_TO_PAYMENT.get(charge.status, PaymentStatus.PROCESSING)
    fields = ["provider_reference", "instructions", "status", "updated_at"]
    if charge.redirect_url:
        # A hosted checkout (SENDI): where the customer goes to pay. Reread
        # first - _note_provider_status above wrote metadata in its own query.
        payment.refresh_from_db(fields=["metadata"])
        payment.metadata = {**(payment.metadata or {}), "checkout_url": charge.redirect_url}
        fields.append("metadata")
    payment.save(update_fields=fields)

    record_audit(
        actor=user, action="DEPOSIT_INITIATED", target=payment, request=request,
        metadata={
            "reference": reference,
            "amount": str(amount),
            "network": network,
            "phone": mask_phone(phone),
        },
    )
    logger.info(
        "deposit_initiated",
        extra={"reference": reference, "amount": str(amount), "provider": provider.key},
    )
    return payment


def submit_deposit_otp(*, user, reference: str, otp: str) -> Payment:
    """Hand a customer's one-time code to the provider.

    The code is a bearer credential for one payment, so this is written as a
    gate rather than a pass-through. Every check below is load-bearing:

    * the payment is locked before it is read, so two submissions cannot both
      see OTP_REQUIRED and both spend an attempt;
    * it must belong to the caller - a reference is guessable enough that
      ownership cannot be assumed from knowing one;
    * it must still be awaiting a code, so a settled payment cannot be nudged;
    * it must not have expired, because the provider has already closed it;
    * attempts are counted and capped, so the reference is not a brute-force
      oracle against a six-digit code.

    The code itself is never stored and never logged.
    """
    digits = "".join(ch for ch in str(otp or "") if ch.isdigit())
    if not 4 <= len(digits) <= 8:
        raise ValidationFailed(
            "Enter the code exactly as it appears in the message.",
            code="INVALID_OTP_FORMAT",
        )

    with transaction.atomic():
        payment = (
            Payment.objects.select_for_update()
            .filter(reference=reference)
            .first()
        )
        if payment is None or payment.user_id != user.id:
            # One message for "no such payment" and "not yours": telling them
            # apart would confirm that a reference exists.
            raise NotFound("We could not find that payment.")

        if payment.status == PaymentStatus.SUCCESS:
            # Already done. Return it rather than erroring - the customer
            # pressing submit twice should not look like a failure.
            return payment

        if payment.status != PaymentStatus.OTP_REQUIRED:
            raise InvalidStateTransition(
                "This payment is not waiting for a code.",
                code="OTP_NOT_EXPECTED",
            )

        # Recorded, not raised, from inside the transaction: raising here would
        # roll back the very status change we want to keep, and the payment
        # would sit at OTP_REQUIRED forever while telling the customer it had
        # expired.
        expired = bool(payment.expires_at and payment.expires_at <= timezone.now())

        if expired:
            payment_pk = payment.pk
        elif payment.otp_attempts >= MAX_OTP_ATTEMPTS:
            raise LimitExceeded(
                "Too many incorrect codes. Please start a new payment.",
                code="OTP_ATTEMPTS_EXCEEDED",
            )
        else:
            # Counted before the call, not after: a submission that times out
            # upstream still consumed an attempt, and crediting the attempt only
            # on a clean response would leave the cap bypassable by hanging up.
            payment.otp_attempts += 1
            payment.save(update_fields=["otp_attempts", "updated_at"])
            attempt = payment.otp_attempts
            provider_reference = payment.provider_reference or payment.reference

    if expired:
        # Its own transaction, so the settlement survives the exception.
        now = timezone.now()
        Payment.objects.filter(pk=payment_pk, status=PaymentStatus.OTP_REQUIRED).update(
            status=PaymentStatus.EXPIRED,
            failure_reason="The payment window closed before it was completed.",
            completed_at=now,
            updated_at=now,
        )
        logger.info("deposit_otp_expired", extra={"reference": reference})
        raise InvalidStateTransition(
            "This payment has expired. Please start a new one.",
            code="PAYMENT_EXPIRED",
        )

    provider = get_payment_provider(payment.provider)
    logger.info(
        "deposit_otp_submitting",
        extra={"reference": payment.reference, "attempt": attempt},
    )

    try:
        charge = provider.submit_otp(reference=provider_reference, otp=digits)
    except ProviderError as exc:
        # Moolre marks a wrong code; any other refusal after the code is not one.
        if not getattr(exc, "wrong_code", payment.provider != "moolre"):
            # The code was fine; the provider refused the payment itself. Telling
            # the customer to retype a correct code (14 Dec 2026) helped nobody.
            now = timezone.now()
            Payment.objects.filter(pk=payment.pk, status=PaymentStatus.OTP_REQUIRED).update(
                status=PaymentStatus.FAILED, completed_at=now, updated_at=now,
                failure_reason="The payment provider refused the payment after the code.")
            logger.warning("deposit_refused_after_otp", extra={"reference": payment.reference})
            raise ValidationFailed(
                "Top-ups are not going through right now. No money was taken from your "
                "account. Please try again later.",
                code="PAYMENT_UNAVAILABLE",
            ) from None
        logger.warning("deposit_otp_rejected", extra={"reference": payment.reference})
        remaining = max(MAX_OTP_ATTEMPTS - attempt, 0)
        raise ValidationFailed(
            # The usual cause is a code from an earlier attempt: every attempt
            # texts a new one. Paystack only says "incorrect", so say both.
            "That code is wrong or from an earlier attempt. Type the code from the newest "
            "message - each attempt sends a new one - and not your Mobile Money PIN."
            if remaining
            else "That code was not accepted, and no attempts remain. "
                 "Please start a new payment.",
            code="OTP_REJECTED",
            details={"attempts_remaining": remaining},
        ) from None

    return _apply_charge_state(payment, charge)


def _apply_charge_state(payment: Payment, charge) -> Payment:
    """Move a payment to the state the provider just reported.

    Deliberately cannot credit a wallet. Money is only ever moved by
    `_credit_payment`, from a verified webhook or our own outbound
    verification - never from a response to an action the customer took in the
    browser, however successful it looks.
    """
    new_status = _CHARGE_TO_PAYMENT.get(charge.status, PaymentStatus.PROCESSING)
    _note_provider_status(payment, charge)

    with transaction.atomic():
        locked = Payment.objects.select_for_update().get(pk=payment.pk)
        if locked.status == PaymentStatus.SUCCESS:
            # A webhook beat us to it, which is the authoritative path.
            return locked

        fields = ["status", "updated_at"]
        locked.status = new_status
        if charge.instructions:
            locked.instructions = charge.instructions[:255]
            fields.append("instructions")
        if charge.failure_reason:
            locked.failure_reason = charge.failure_reason[:255]
            fields.append("failure_reason")
        if new_status in TERMINAL_PAYMENT_STATUSES and new_status != PaymentStatus.SUCCESS:
            locked.completed_at = timezone.now()
            fields.append("completed_at")
        locked.save(update_fields=fields)

    if new_status == PaymentStatus.SUCCESS:
        # The provider says it is paid. Confirm it against the authoritative
        # verify endpoint, which is also what credits the wallet, rather than
        # trusting this response.
        locked = reconcile_payment(locked)

    logger.info(
        "deposit_state_applied",
        extra={"reference": locked.reference, "status": locked.status},
    )
    return locked


def _note_provider_status(payment: Payment, charge, *, initial: bool = False) -> None:
    """Remember what the provider literally said, for whoever debugs this next.

    Diagnostic only: nothing reads these fields to decide anything about money.
    They exist because a report of "the code never arrived" is unanswerable
    without them - our own status is a normalised summary, and the difference
    between Paystack answering `send_otp` and `pay_offline` is exactly the
    detail that summary throws away.
    """
    raw = str((getattr(charge, "raw", None) or {}).get("status", "") or "")[:40]
    if not raw:
        return
    now = timezone.now().isoformat()
    try:
        with transaction.atomic():
            locked = Payment.objects.select_for_update().only("metadata").get(pk=payment.pk)
            meta = dict(locked.metadata or {})
            if initial:
                meta["provider_status_initial"] = raw
            meta["provider_status_latest"] = raw
            meta["provider_checked_at"] = now
            Payment.objects.filter(pk=payment.pk).update(metadata=meta)
    except Exception:
        # Losing a diagnostic must never cost a payment.
        logger.warning("provider_status_note_failed", extra={"reference": payment.reference})


#: How recent an unfinished hosted checkout must be to send the customer back to it.
OPEN_CHECKOUT_MINUTES = 15


def _open_checkout(user, provider, amount) -> Payment | None:
    """The customer's unfinished hosted checkout for this amount, if it is still open.

    Asked of the provider first: a checkout it has already failed (or been
    paid) is settled as usual, and a fresh one is started instead - the
    customer is never sent back to a page that can no longer take payment.
    """
    if not getattr(provider, "hosted_checkout", False):
        return None
    now = timezone.now()
    candidate = (Payment.objects.filter(
        user=user, provider=provider.key, status=PaymentStatus.PENDING, amount=amount,
        created_at__gte=now - timedelta(minutes=OPEN_CHECKOUT_MINUTES),
        expires_at__gt=now,
    ).order_by("-created_at").first())
    if candidate is None or not (candidate.metadata or {}).get("checkout_url"):
        return None
    candidate = reconcile_payment(candidate)
    if candidate.status != PaymentStatus.PENDING:
        return None
    logger.info("deposit_checkout_reopened", extra={"reference": candidate.reference})
    return candidate


#: How many unfinished deposits one user may have in 15 minutes.
MAX_PENDING_DEPOSITS = 3


def _pending_deposit_count(user) -> int:
    # All the unfinished states. Counting only the original two let a customer
    # stack up any number of payments stuck waiting for a code.
    return Payment.objects.filter(
        user=user,
        status__in=AWAITING_PAYMENT_STATUSES,
        created_at__gte=timezone.now() - timedelta(minutes=15),
    ).count()


def _too_many_pending() -> LimitExceeded:
    return LimitExceeded(
        "You have unfinished payments. Complete or cancel them before starting another.",
        code="TOO_MANY_PENDING_DEPOSITS",
    )


def _check_pending_deposits(user) -> None:
    """Stop a user stacking up prompts they never approve."""
    pending = _pending_deposit_count(user)
    if pending >= MAX_PENDING_DEPOSITS:
        flag(
            user=user,
            kind=SuspiciousActivity.Kind.DEPOSIT_ANOMALY,
            level=SuspicionLevel.LOW,
            description=f"{pending} deposits left pending in 15 minutes.",
        )
        raise _too_many_pending()


#: How many different numbers one account may send payment prompts to in 24 hours.
#: In Dec 2026 fraudsters prompted thousands of strangers, about 10 per account.
MAX_DEPOSIT_PHONES_PER_DAY = 3


def _check_phone_limit(user, phone) -> None:
    """Refuse a prompt to a new number once the day's numbers are used up.

    Call it under the wallet lock, or requests sent together all pass. Failed
    payments count: the stranger was still prompted.
    """
    used = set(
        Payment.objects.filter(user=user, created_at__gte=timezone.now() - timedelta(days=1))
        # A manual top-up's number is who sent the money; nobody is prompted.
        .exclude(provider="manual")
        .values_list("phone", flat=True)
    )
    if phone not in used and len(used) >= MAX_DEPOSIT_PHONES_PER_DAY:
        logger.warning("deposit_phone_limit", extra={"user_id": str(user.pk)})
        raise LimitExceeded(
            f"You can top up from {MAX_DEPOSIT_PHONES_PER_DAY} phone numbers in 24 hours. "
            "Use a number you have already used, or try again later.",
            code="TOO_MANY_DEPOSIT_PHONES",
        )


# ---------------------------------------------------------------------------
# Webhooks
# ---------------------------------------------------------------------------


class WebhookResult:
    def __init__(self, status: str, detail: str = "", payment: Payment | None = None):
        self.status = status
        self.detail = detail
        self.payment = payment

    def as_dict(self) -> dict:
        return {"status": self.status, "detail": self.detail}


def process_webhook(*, provider_key: str, raw_body: bytes, headers: dict,
                    remote_ip: str | None = None) -> WebhookResult:
    """Verify, record and act on one provider callback.

    Returns a result rather than raising, because a webhook endpoint should
    answer 200 for anything it has safely recorded - providers retry on
    non-2xx, and retrying a *duplicate* is pointless noise.
    """
    provider = get_payment_provider(provider_key)

    if not provider.verify_webhook(raw_body, headers):
        claimed = _claimed_identity(raw_body)
        logger.error("webhook_signature_invalid", extra={"provider": provider_key, **claimed})
        _record_event(
            provider_key=provider_key,
            event_id=f"unverified:{hashlib.sha256(raw_body).hexdigest()[:32]}",
            event_type="unverified",
            reference="",
            signature_valid=False,
            payload=claimed,
            headers=headers,
            raw_body=raw_body,
            remote_ip=remote_ip,
        )
        return WebhookResult("invalid_signature", "Signature verification failed.")

    try:
        event = provider.parse_webhook(raw_body, headers)
    except ProviderError as exc:
        # Genuinely from the provider (the signature checked out) but not in a
        # shape we understand - usually a new event type or an API change. It
        # must not vanish: store it where the admin health check counts it, so a
        # human sees a payment callback we could not read.
        logger.error("webhook_unparseable", extra={"provider": provider_key})
        record, _ = _record_event(
            provider_key=provider_key,
            event_id=f"unparsed:{hashlib.sha256(raw_body).hexdigest()[:32]}",
            event_type=UNPARSED_EVENT_TYPE,
            reference="",
            signature_valid=True,
            payload={"raw": raw_body.decode("utf-8", errors="replace")[:20000]},
            headers=headers,
            raw_body=raw_body,
            remote_ip=remote_ip,
        )
        if record is not None:
            record.mark_processed(error=f"unparseable: {exc}")
        return WebhookResult("unparseable", str(exc))

    record, created = _record_event(
        provider_key=provider_key,
        event_id=event.event_id,
        event_type=event.event_type,
        reference=event.reference,
        signature_valid=True,
        payload=event.raw,
        headers=headers,
        raw_body=raw_body,
        remote_ip=remote_ip,
    )

    if not created:
        # Seen before - but "seen" is not "applied". If a previous attempt
        # recorded the event and then failed to apply it, answering "duplicate"
        # here would mean the provider's retry is swallowed and the customer is
        # never credited. Re-applying is safe: the ledger's unique idempotency
        # key makes a successful replay a no-op.
        if record is not None and record.signature_valid and not record.processed:
            logger.warning(
                "webhook_reprocessing_after_failure",
                extra={"provider": provider_key, "event_id": event.event_id},
            )
        else:
            logger.info(
                "webhook_duplicate_ignored",
                extra={"provider": provider_key, "event_id": event.event_id},
            )
            return WebhookResult("duplicate", "Already processed.")

    if record is None:
        # Could neither create nor find the event row. Refuse rather than act on
        # a callback we have not managed to record.
        logger.error("webhook_record_missing", extra={"event_id": event.event_id})
        return WebhookResult("unrecorded", "Could not record the event.")

    try:
        payment = _apply_event(event, provider_key)
    except Exception as exc:
        record.mark_processed(error=repr(exc))
        logger.exception("webhook_processing_failed", extra={"event_id": event.event_id})
        # Re-raised so the endpoint answers 5xx and the provider retries. The
        # retry is what the reprocessing branch above exists to serve.
        raise

    if payment is not None:
        PaymentWebhookEvent.objects.filter(pk=record.pk).update(payment=payment)
    record.mark_processed()
    return WebhookResult("processed", "", payment)


def _claimed_identity(raw_body: bytes) -> dict:
    """The event type and id a rejected webhook says it carries - nothing more.

    Without these, 1,834 MojoPay callbacks rejected between 26 Nov and 1 Dec
    2026 could not be traced to any event. They are what an unverified sender
    *claims*: kept for diagnosis, never acted on, and the body itself is still
    not stored.
    """
    try:
        body = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {"claimed_type": "", "claimed_id": ""}
    if not isinstance(body, dict):
        return {"claimed_type": "", "claimed_id": ""}

    def text(value) -> str:
        return value[:64] if isinstance(value, str) else ""

    return {
        "claimed_type": text(body.get("type")) or text(body.get("event")),
        "claimed_id": text(body.get("id")),
    }


def _record_event(*, provider_key: str, event_id: str, event_type: str, reference: str,
                  signature_valid: bool, payload: dict, headers: dict, raw_body: bytes,
                  remote_ip: str | None):
    kept = {
        key.lower(): value
        for key, value in headers.items()
        if key.lower() in _KEPT_HEADERS
    }
    # A signature is not a secret we need to keep in plain text.
    for key in list(kept):
        if "signature" in key:
            kept[key] = "[PRESENT]"

    try:
        # Savepoint: a duplicate event is expected, and its IntegrityError must
        # not poison the surrounding transaction.
        with transaction.atomic():
            record = PaymentWebhookEvent.objects.create(
                provider=provider_key,
                event_id=event_id[:128] or "unknown",
                event_type=event_type[:64],
                reference=reference[:64],
                signature_valid=signature_valid,
                payload=redact_mapping(payload or {}),
                headers=kept,
                body_sha256=hashlib.sha256(raw_body).hexdigest(),
                remote_ip=remote_ip or None,
            )
        return record, True
    except IntegrityError:
        existing = PaymentWebhookEvent.objects.filter(
            provider=provider_key, event_id=event_id[:128]
        ).first()
        return existing, False


def _apply_event(event, provider_key: str) -> Payment | None:
    payment = Payment.objects.filter(reference=event.reference).first()
    if payment is None:
        logger.error(
            "webhook_unknown_reference",
            extra={"provider": provider_key, "reference": event.reference},
        )
        return None

    if payment.provider != provider_key:
        # A valid signature from provider A says nothing about a payment made
        # with provider B. Without this check, a callback signed by any enabled
        # adapter could settle any payment whose reference it could learn.
        logger.error(
            "webhook_provider_mismatch",
            extra={
                "reference": payment.reference,
                "payment_provider": payment.provider,
                "webhook_provider": provider_key,
            },
        )
        flag(
            user=payment.user,
            kind=SuspiciousActivity.Kind.DEPOSIT_ANOMALY,
            level=SuspicionLevel.HIGH,
            description="A webhook from a different provider tried to settle this payment.",
            evidence={
                "reference": payment.reference,
                "payment_provider": payment.provider,
                "webhook_provider": provider_key,
            },
            dedupe_hours=0,
        )
        return None

    if "dispute" in (event.event_type or ""):
        # A chargeback after we credited the wallet. Never auto-reversed - the
        # money may already be spent - but a human must see it.
        flag(
            user=payment.user,
            kind=SuspiciousActivity.Kind.DEPOSIT_ANOMALY,
            level=SuspicionLevel.HIGH,
            description="The payment provider reported a dispute on this deposit.",
            evidence={"reference": payment.reference, "event": event.event_type},
            dedupe_hours=0,
        )
        return payment

    target_status = _CHARGE_TO_PAYMENT.get(event.status)
    if target_status is None or target_status not in TERMINAL_PAYMENT_STATUSES:
        # PENDING / PROCESSING, or an event type that does not move money:
        # recorded above, nothing to apply.
        return payment

    if target_status == PaymentStatus.SUCCESS:
        return _credit_payment(payment, event)

    return _mark_unsuccessful(payment, target_status, event.failure_reason)


#: How far above the requested amount a callback may go before we stop
#: crediting automatically. A genuine over-payment is rare; a provider bug that
#: scales amounts (subunits mistaken for units, say) is not, and auto-crediting
#: it would hand out money we never received.
OVERPAYMENT_TOLERANCE = Decimal("1.05")


def _hold_for_review(payment: Payment, *, reason: str, description: str,
                     evidence: dict) -> Payment:
    """Park a payment the provider says is paid but we will not credit automatically.

    A held payment may be money we have actually received, so it must never be
    swept up later as "expired": clearing `expires_at` takes it out of the
    expiry sweep (as a claimed manual top-up is), and it stays PROCESSING until
    a person decides. The abuse signal is raised once per payment - the
    reconciliation sweep re-checks held payments every couple of minutes, and
    each check used to raise another HIGH signal for the same money.
    """
    with transaction.atomic():
        locked = _lock_payment(payment.pk)
        if locked.credited_at is not None:
            return locked
        meta = dict(locked.metadata or {})
        first_time = not meta.get("held_for_review")
        meta["held_for_review"] = reason[:255]
        Payment.objects.filter(pk=locked.pk).update(
            status=PaymentStatus.PROCESSING, failure_reason=reason[:255], expires_at=None,
            metadata=meta, updated_at=timezone.now(),
        )
    if first_time:
        flag(
            user=payment.user,
            kind=SuspiciousActivity.Kind.DEPOSIT_ANOMALY,
            level=SuspicionLevel.HIGH,
            description=description,
            evidence=evidence,
            dedupe_hours=0,
        )
        logger.error("payment_held_for_review", extra=evidence)
    payment.refresh_from_db()
    return payment


def _credit_payment(payment: Payment, event) -> Payment:
    """Move money into the wallet, exactly once, atomically."""
    if Payment.objects.filter(pk=payment.pk, credited_at__isnull=False).exists():
        # Already credited (a late duplicate, or a sweep re-checking it): nothing
        # to compare or flag again.
        payment.refresh_from_db()
        return payment

    expected = quantize(payment.amount)
    credited_amount = quantize(event.amount) if event.amount is not None else expected

    if (event.currency or payment.currency).upper() != payment.currency.upper():
        # An amount in another currency is a different number entirely. Never
        # convert or credit it automatically.
        return _hold_for_review(
            payment,
            reason="Currency received does not match; held for review.",
            description="Webhook currency did not match the deposit currency.",
            evidence={"reference": payment.reference, "expected": payment.currency,
                      "received": event.currency},
        )

    if event.amount is not None and credited_amount != expected:
        mismatch = {
            "reference": payment.reference,
            "expected": str(expected),
            "received": str(credited_amount),
        }
        if credited_amount > expected * OVERPAYMENT_TOLERANCE:
            # Under-payment credits what arrived - the user gets what they paid.
            # A large over-payment does not: crediting it would create a
            # liability out of what is far more likely to be a provider or
            # integration bug. Hold it for a human instead.
            return _hold_for_review(
                payment,
                reason="Amount received exceeds the requested amount; held for review.",
                description="Webhook amount did not match the requested deposit amount.",
                evidence=mismatch,
            )
        logger.error("payment_amount_mismatch", extra=mismatch)
        flag(
            user=payment.user,
            kind=SuspiciousActivity.Kind.DEPOSIT_ANOMALY,
            level=SuspicionLevel.HIGH,
            description="Webhook amount did not match the requested deposit amount.",
            evidence=mismatch,
            dedupe_hours=0,
        )

    with transaction.atomic():
        locked = _lock_payment(payment.pk)

        if locked.credited_at is not None:
            logger.info("payment_already_credited", extra={"reference": locked.reference})
            return locked

        wallet = get_or_create_wallet(locked.user)

        entry = credit_deposit(
            wallet=wallet,
            amount=credited_amount,
            # The payment reference is the idempotency key. Even if this row's
            # credited_at guard were somehow bypassed, the ledger's unique index
            # would still refuse a second credit.
            idempotency_key=f"deposit:{locked.reference}",
            payment_reference=locked.reference,
            provider=locked.provider,
            payment_id=locked.pk,
        )

        Payment.objects.filter(pk=locked.pk).update(
            status=PaymentStatus.SUCCESS,
            credited_at=timezone.now(),
            ledger_entry_id=entry.id,
            completed_at=timezone.now(),
            provider_reference=event.provider_reference or locked.provider_reference,
            failure_reason="",
        )

    payment.refresh_from_db()

    def _notify():
        from apps.notifications.services import notify

        notify(
            payment.user,
            event="PAYMENT_SUCCESSFUL",
            title="Payment received",
            body=f"Your wallet has been credited with {format_ghs(credited_amount)}.",
            channels=("EMAIL", "IN_APP"),
            context={"amount": str(credited_amount), "reference": payment.reference},
            metadata={"payment_reference": payment.reference},
        )

    transaction.on_commit(_notify)

    def _referral():
        # A first top-up is what unlocks an invited friend's welcome bonus.
        # Never allowed to touch the deposit itself.
        try:
            from apps.referrals.services import process_for_user

            process_for_user(payment.user)
        except Exception:
            logger.exception("referral_after_deposit_failed",
                             extra={"reference": payment.reference})

    transaction.on_commit(_referral)

    record_audit(
        actor=payment.user, action="DEPOSIT_CREDITED", target=payment,
        metadata={"reference": payment.reference, "amount": str(credited_amount)},
    )
    logger.info(
        "deposit_credited",
        extra={"reference": payment.reference, "amount": str(credited_amount)},
    )
    return payment


def _lock_payment(payment_id) -> Payment:
    queryset = Payment.objects.filter(pk=payment_id)
    if connection.features.has_select_for_update:
        queryset = queryset.select_for_update()
    return queryset.get()


def _mark_unsuccessful(payment: Payment, status: str, reason: str) -> Payment:
    if payment.status in TERMINAL_PAYMENT_STATUSES:
        # Never walk a settled payment backwards on a late callback.
        logger.info(
            "payment_terminal_status_kept",
            extra={"reference": payment.reference, "status": payment.status},
        )
        return payment

    Payment.objects.filter(pk=payment.pk).exclude(
        status__in=list(TERMINAL_PAYMENT_STATUSES)
    ).update(
        status=status,
        failure_reason=(reason or "")[:255],
        completed_at=timezone.now(),
    )
    payment.refresh_from_db()

    if status == PaymentStatus.FAILED:
        from apps.notifications.models import Notification
        from apps.notifications.services import notify

        title = "Payment did not go through"
        # One email per account a day: on 25 Dec 2026 prompt fraud sent 2,985 of these
        # and used up the credits that sign-up codes are sent with.
        emailed_today = Notification.objects.filter(
            user=payment.user, event="PAYMENT_FAILED", title=title, channel="EMAIL",
            created_at__gte=timezone.now() - timedelta(days=1),
        ).exists()
        notify(
            payment.user,
            event="PAYMENT_FAILED",
            title=title,
            body="Your Mobile Money payment was not completed. No money has left your account.",
            channels=("IN_APP",) if emailed_today else ("EMAIL", "IN_APP"),
            context={"reference": payment.reference, "amount": str(payment.amount)},
        )

    logger.info(
        "payment_marked", extra={"reference": payment.reference, "status": status}
    )
    return payment


# ---------------------------------------------------------------------------
# Reconciliation - the safety net for lost webhooks
# ---------------------------------------------------------------------------


def reconcile_payment(payment: Payment) -> Payment:
    """Ask the provider what really happened, and apply it.

    Webhooks get lost. Without this, a user whose callback vanished would have
    paid and received nothing.
    """
    provider = get_payment_provider(payment.provider)
    try:
        charge = provider.fetch_charge(payment.reference)
    except Exception:
        logger.warning("payment_reconcile_failed", extra={"reference": payment.reference})
        return payment

    _note_provider_status(payment, charge)

    held = str((getattr(charge, "raw", None) or {}).get("held") or "")
    if held:
        # The provider says paid, but something about it does not add up (the
        # adapter explains what). Not credited, and never left to expire.
        return _hold_for_review(
            payment,
            reason="Payment reported as successful but could not be confirmed; "
                   "held for review.",
            description="The payment provider reported a success we could not confirm.",
            evidence={"reference": payment.reference, "problem": held[:80]},
        )

    if charge.status == ChargeStatus.SUCCESS:
        from apps.payments.base import WebhookEventDTO

        synthetic = WebhookEventDTO(
            event_id=f"reconcile:{payment.reference}",
            event_type="reconciliation",
            reference=payment.reference,
            status=ChargeStatus.SUCCESS,
            provider_reference=charge.provider_reference,
            amount=charge.amount if charge.amount is not None else Decimal(payment.amount),
            currency=charge.currency,
        )
        return _credit_payment(payment, synthetic)

    target = _CHARGE_TO_PAYMENT.get(charge.status)
    if (target == PaymentStatus.CANCELLED and payment.expires_at
            and payment.expires_at > timezone.now()):
        # Paystack's verify answers `abandoned` for a charge still waiting on
        # the customer - a code not yet entered, a prompt not yet approved. It
        # is not final until the payment window closes: cancelling on it
        # killed every send_otp deposit (all of Telecel) a second after it
        # started, before the customer could type the code. The expiry sweep
        # settles it once the window has passed.
        return payment
    if target and target in TERMINAL_PAYMENT_STATUSES:
        return _mark_unsuccessful(payment, target, charge.failure_reason)
    return payment


def replay_failed_webhook(record: PaymentWebhookEvent) -> bool:
    """Re-apply a verified event that was recorded but never applied.

    Providers give up retrying after a handful of attempts, so waiting for one
    is not a recovery plan. This lets a scheduled sweep - or an operator -
    finish the job from the raw payload we stored.
    """
    if record.processed or not record.signature_valid:
        return False

    provider = get_payment_provider(record.provider)
    try:
        event = provider.parse_webhook_payload(record.payload)
    except (AttributeError, NotImplementedError):
        # Adapter cannot rebuild an event from a stored payload.
        logger.error(
            "webhook_replay_unsupported",
            extra={"provider": record.provider, "event_id": record.event_id},
        )
        return False
    except Exception:
        logger.exception("webhook_replay_parse_failed", extra={"event_id": record.event_id})
        return False

    try:
        payment = _apply_event(event, record.provider)
    except Exception as exc:
        record.mark_processed(error=repr(exc))
        logger.exception("webhook_replay_failed", extra={"event_id": record.event_id})
        return False

    if payment is not None:
        PaymentWebhookEvent.objects.filter(pk=record.pk).update(payment=payment)
    record.mark_processed()
    logger.info("webhook_replayed", extra={"event_id": record.event_id})
    return True


def retry_webhook(record: PaymentWebhookEvent) -> tuple[bool, str]:
    """An operator's retry of one failed callback: (applied, what happened).

    Unlike the sweep, this also takes callbacks we could not parse when they
    arrived: a parser fixed since then may read them now. Both live adapters
    (Moolre, MojoPay) treat a callback as a prompt and ask the provider what
    actually happened before anything is credited, and the ledger's idempotency
    key makes crediting the same payment twice impossible - so a retry can only
    ever apply money the provider confirms and we have not yet credited.
    """
    if record.processed:
        return False, "Already applied."
    if not record.signature_valid:
        return False, "Not verified as coming from the provider; never applied."

    if record.event_type != UNPARSED_EVENT_TYPE:
        if replay_failed_webhook(record):
            return True, "Applied."
        record.refresh_from_db(fields=["processing_error"])
        return False, record.processing_error or "Could not be applied."

    raw = (record.payload or {}).get("raw")
    if not isinstance(raw, str) or not raw:
        return False, "The stored callback has no body to read."
    provider = get_payment_provider(record.provider)
    try:
        event = provider.parse_webhook(raw.encode("utf-8"), {})
    except ProviderError as exc:
        record.mark_processed(error=f"unparseable: {exc}")
        return False, f"Still unreadable: {exc}"
    except Exception as exc:
        record.mark_processed(error=repr(exc))
        logger.exception("webhook_retry_parse_failed", extra={"event_id": record.event_id})
        return False, "Could not be read."

    try:
        payment = _apply_event(event, record.provider)
    except Exception as exc:
        record.mark_processed(error=repr(exc))
        logger.exception("webhook_retry_failed", extra={"event_id": record.event_id})
        return False, f"Could not be applied: {exc!r}"[:300]

    update = {"reference": (event.reference or "")[:64]}
    if payment is not None:
        update["payment"] = payment
    PaymentWebhookEvent.objects.filter(pk=record.pk).update(**update)
    record.mark_processed()
    logger.info("webhook_retried", extra={"event_id": record.event_id})
    return True, "Applied."


def dismiss_webhook(record: PaymentWebhookEvent, *, admin, note: str) -> None:
    """Take a callback that moves no money off the failed list, with the reason kept."""
    PaymentWebhookEvent.objects.filter(pk=record.pk).update(
        processed=True,
        processing_error=f"Dismissed by {admin.email}: {note}"[:2000],
    )

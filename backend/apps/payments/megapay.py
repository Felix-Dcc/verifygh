"""MegaPay adapter (Ghana mobile money: a direct prompt on the payer's phone).

19 Dec 2026. Built from MegaPay's own public docs, read that day, and nothing
else: megapaymerchant.com/developers/docs, /developers/api-reference and
/developers/webhooks. MegaPay resells Moolre as its processor.

    POST /api/v1/payments        - Bearer secret key, Idempotency-Key; direct:
                                   true, amount (pesewas), reference, channel
                                   (MTN | TELECEL | AT), customer.phone
                                   (0-prefixed). Answers a payment (txn_...)
                                   with stage awaiting_authorization, or
                                   otp_required plus checkout_url, where the
                                   customer finishes an SMS check
    GET  /api/v1/payments/:id    - the payment; checked with the processor first
    GET  /api/v1/payments        - a list, newest first (used only to find a
                                   payment whose create call timed out)
    webhook                      - MegaPay-Signature: t=<unix>,v1=<hex>, the hex
                                   being HMAC-SHA256 of "{t}.{raw_body}" keyed by
                                   the endpoint's whsec_ secret; reject t
                                   outside +-300 s

MegaPay adds a 5% platform charge on top, paid by the customer: `amount` stays
our price, so `amount` is what we credit.

As for every adapter here, a webhook is only a prompt: the payment is fetched
and only that answer settles. SUCCESS needs our reference, GHS, live mode and a
readable amount; anything less is held for staff, never credited on a guess.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from decimal import Decimal
from urllib.parse import quote, urlparse

import requests
from django.conf import settings

from apps.accounts.constants import MomoNetwork
from apps.common.errors import ProviderError, ServiceUnavailable
from apps.common.idempotency import derive
from apps.payments.base import ChargeDTO, ChargeStatus, PaymentProvider, WebhookEventDTO

logger = logging.getLogger("verifygh.payments.megapay")

REQUEST_TIMEOUT = 25
BASE_URL = "https://www.megapaymerchant.com/api/v1"
CHECKOUT_HOSTS = {"megapaymerchant.com", "www.megapaymerchant.com"}
SIGNATURE_TOLERANCE = 300

CHANNELS = {MomoNetwork.MTN: "MTN", MomoNetwork.TELECEL: "TELECEL", MomoNetwork.AT: "AT"}

_STATUSES = {
    "initiated": ChargeStatus.PENDING,
    "pending": ChargeStatus.PROCESSING,
    "successful": ChargeStatus.SUCCESS,
    "failed": ChargeStatus.FAILED,
    "expired": ChargeStatus.EXPIRED,
    "cancelled": ChargeStatus.CANCELLED,
    # Refunded before we credited: never credit it.
    "refunded": ChargeStatus.FAILED,
    "partially_refunded": ChargeStatus.FAILED,
}

PROMPT_INSTRUCTIONS = (
    "Approve the prompt on your phone and enter your Mobile Money PIN. "
    "If no prompt appears, check your approvals menu (MTN: dial *170#, then My Approvals)."
)


def local_phone(phone: str) -> str:
    """+233241234567 or 233241234567 -> 0241234567, the format MegaPay takes."""
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    if digits.startswith("233") and len(digits) == 12:
        return "0" + digits[3:]
    return digits


def safe_checkout_url(url: str) -> str:
    """The URL if it is an https page on MegaPay's own host, else ""."""
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return ""
    if parsed.scheme == "https" and parsed.hostname in CHECKOUT_HOSTS:
        return parsed.geturl()
    return ""


def _cedis(pesewas) -> Decimal | None:
    try:
        value = int(pesewas)
    except (TypeError, ValueError):
        return None
    return (Decimal(value) / 100).quantize(Decimal("0.01")) if value > 0 else None


class MegaPayProvider(PaymentProvider):
    key = "megapay"
    display_name = "MegaPay Mobile Money"
    supported_networks = (MomoNetwork.MTN, MomoNetwork.TELECEL, MomoNetwork.AT)
    customer_fee_note = (
        "Our payment partner adds a 5% charge to the prompt on your phone - GH₵20.00 shows as "
        "GH₵21.00. Your wallet is credited the full amount you enter."
    )

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        credentials = settings.PAYMENT_CREDENTIALS.get("megapay", {})
        self.secret_key = str(credentials.get("secret_key") or "")
        self.webhook_secret = str(credentials.get("webhook_secret") or "")
        self._session = requests.Session()

    @property
    def is_configured(self) -> bool:
        return bool(self.secret_key and self.webhook_secret)

    # -- transport -------------------------------------------------------

    def _request(self, method: str, path: str, *, body: dict | None = None,
                 params: dict | None = None, idempotency_key: str = "") -> tuple[int, dict]:
        if not self.is_configured:
            raise ServiceUnavailable("Payments are not available right now.",
                                     code="PAYMENT_PROVIDER_NOT_CONFIGURED")
        headers = {"Authorization": f"Bearer {self.secret_key}",
                   "Accept": "application/json", "Content-Type": "application/json"}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        try:
            response = self._session.request(method, f"{BASE_URL}{path}", json=body,
                                             params=params, headers=headers,
                                             timeout=REQUEST_TIMEOUT)
        except requests.Timeout as exc:
            # Not a failure: the request may have been taken. Reconciliation decides.
            logger.warning("megapay_timeout", extra={"path": path})
            raise ProviderError("The payment provider did not respond in time.") from exc
        except requests.RequestException as exc:
            logger.warning("megapay_transport_error", extra={"path": path})
            raise ProviderError("We could not reach the payment provider.") from exc

        if response.status_code == 401:
            logger.error("megapay_key_refused")
            raise ServiceUnavailable("Payments are not available right now.",
                                     code="PAYMENT_PROVIDER_AUTH_FAILED")
        if response.status_code == 429:
            raise ServiceUnavailable(
                "Too many payment attempts. Please wait a minute and try again.",
                code="PAYMENT_PROVIDER_RATE_LIMITED")
        try:
            payload = response.json()
        except ValueError:
            payload = None
        return response.status_code, payload if isinstance(payload, dict) else {}

    @staticmethod
    def _error_code(payload: dict) -> str:
        error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        return str(error.get("code") or "")[:60]

    # -- charges ---------------------------------------------------------

    def initiate_charge(self, *, amount: Decimal, currency: str, phone: str, network: str,
                        reference: str, email: str = "",
                        metadata: dict | None = None) -> ChargeDTO:
        channel = CHANNELS.get(network)
        if channel is None:
            raise ProviderError("This network is not supported.")
        frontend = settings.VERIFYGH["FRONTEND_URL"].rstrip("/")
        status_code, payload = self._request("POST", "/payments", idempotency_key=reference, body={
            "direct": True,
            "amount": int((Decimal(amount) * 100).to_integral_value()),
            "currency": "GHS",
            "reference": reference,
            "channel": channel,
            "customer": {"phone": local_phone(phone), **({"email": email} if email else {})},
            "description": f"VerifyGH wallet top-up {reference}",
            # Only used after an SMS check on MegaPay's page.
            "callback_url": f"{frontend}/wallet/deposit?reference={quote(reference)}",
            "metadata": {"reference": reference},
        })
        payment_id = str(payload.get("id") or "")
        if status_code >= 400 or not payment_id:
            code = self._error_code(payload)
            # MegaPay's wording is for staff, never the customer.
            logger.error("megapay_payment_refused", extra={
                "reference": reference, "status": status_code, "error_code": code})
            if code == "too_many_attempts":
                error = ProviderError("Too many payment attempts from this number. "
                                      "Please wait a few minutes and try again.")
            else:
                error = ProviderError("The payment could not be started. Please try again.")
            error.provider_code = code or str(status_code)
            raise error

        stage = str(payload.get("stage") or "").lower()
        said = str(payload.get("status") or "").lower()
        logger.info("megapay_payment_created", extra={"reference": reference,
                                                      "payment": payment_id[:40], "stage": stage})
        if stage == "otp_required":
            checkout = safe_checkout_url(payload.get("checkout_url"))
            if not checkout:
                logger.error("megapay_bad_checkout_url", extra={"reference": reference})
                raise ProviderError("The payment could not be started. Please try again.")
            # PENDING + redirect_url: the deposit page sends the customer there.
            return ChargeDTO(provider_reference=payment_id, status=ChargeStatus.PENDING,
                             amount=amount, redirect_url=checkout,
                             instructions="Confirm the code sent to your phone to continue.",
                             raw={"status": said[:40], "stage": stage[:40]})

        status = _STATUSES.get(said, ChargeStatus.PROCESSING)
        if status in (ChargeStatus.PENDING, ChargeStatus.PROCESSING):
            status = ChargeStatus.PHONE_AUTH_REQUIRED
        return ChargeDTO(provider_reference=payment_id, status=status, amount=amount,
                         instructions=PROMPT_INSTRUCTIONS,
                         failure_reason=("The payment was not completed."
                                         if status == ChargeStatus.FAILED else ""),
                         raw={"status": said[:40], "stage": stage[:40]})

    def _payment_id(self, reference: str) -> str:
        from apps.payments.models import Payment

        known = (Payment.objects.filter(provider=self.key, reference=reference)
                 .values_list("provider_reference", flat=True).first())
        if known:
            return known
        # The create call timed out before we learned the id: look it up by our
        # reference among the most recent payments.
        status_code, data = self._request("GET", "/payments", params={"limit": 100})
        rows = data.get("data") if status_code < 400 and isinstance(data.get("data"), list) else []
        for row in rows:
            if isinstance(row, dict) and row.get("reference") == reference:
                return str(row.get("id") or "")
        return ""

    def fetch_charge(self, reference: str) -> ChargeDTO:
        payment_id = self._payment_id(reference)
        if not payment_id:
            # Not there (yet): never failed on a guess - the expiry sweep closes it.
            return ChargeDTO(provider_reference="", status=ChargeStatus.PENDING,
                             raw={"status": "not-found"})
        status_code, data = self._request("GET", f"/payments/{quote(payment_id, safe='')}")
        if status_code == 404:
            return ChargeDTO(provider_reference=payment_id, status=ChargeStatus.PENDING,
                             raw={"status": "not-found"})
        if status_code >= 400 or not data:
            logger.error("megapay_fetch_failed", extra={"reference": reference,
                                                        "status": status_code,
                                                        "error_code": self._error_code(data)})
            raise ProviderError("The payment provider returned an unreadable response.")

        said = str(data.get("status") or "").strip().lower()
        status = _STATUSES.get(said, ChargeStatus.PROCESSING)
        raw = {"status": said[:40], "payment": payment_id[:40]}
        amount = None
        if status == ChargeStatus.SUCCESS:
            problem = self._success_problem(data, reference)
            if problem:
                logger.error("megapay_success_held", extra={"reference": reference,
                                                            "problem": problem})
                return ChargeDTO(provider_reference=payment_id,
                                 status=ChargeStatus.PROCESSING, raw={**raw, "held": problem})
            amount = _cedis(data.get("amount"))

        return ChargeDTO(
            provider_reference=payment_id, status=status, amount=amount,
            failure_reason=("The payment was not completed."
                            if status in (ChargeStatus.FAILED, ChargeStatus.CANCELLED,
                                          ChargeStatus.EXPIRED) else ""),
            raw=raw,
        )

    @staticmethod
    def _success_problem(data: dict, reference: str) -> str:
        if str(data.get("reference") or "") != reference:
            return "reference-mismatch"
        if str(data.get("currency") or "").upper() != "GHS":
            return "currency"
        if data.get("livemode") is not True and not settings.DEBUG:
            return "test-mode"   # sandbox money is not money
        if _cedis(data.get("amount")) is None:
            return "no-amount"
        return ""

    # -- webhooks --------------------------------------------------------

    def verify_webhook(self, raw_body: bytes, headers: dict) -> bool:
        if not self.webhook_secret:
            logger.error("megapay_webhook_no_secret")
            return False
        parts = dict(part.strip().split("=", 1)
                     for part in str(headers.get("megapay-signature") or "").split(",")
                     if "=" in part)
        stamp, provided = parts.get("t", ""), parts.get("v1", "").lower()
        try:
            fresh = abs(time.time() - int(stamp)) <= SIGNATURE_TOLERANCE
        except ValueError:
            fresh = False
        expected = hmac.new(self.webhook_secret.encode("utf-8"),
                            stamp.encode("utf-8") + b"." + raw_body,
                            hashlib.sha256).hexdigest()
        ok = fresh and bool(provided) and hmac.compare_digest(provided, expected)
        if not ok:
            logger.error("megapay_webhook_rejected", extra={"stale": not fresh})
        return ok

    def parse_webhook(self, raw_body: bytes, headers: dict) -> WebhookEventDTO:
        """A webhook is a prompt: the payment itself says what happened."""
        from apps.payments.models import Payment

        try:
            event = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ProviderError("Unreadable webhook payload.") from exc
        obj = event.get("data") if isinstance(event, dict) else None
        if not isinstance(obj, dict):
            raise ProviderError("Unreadable webhook payload.")

        claimed = str(event.get("type") or "")[:60]
        if obj.get("object") != "payment":
            # Refunds, payouts, invoices: no customer top-up to apply.
            return WebhookEventDTO(
                event_id=derive("megapay", str(event.get("id") or ""), claimed),
                event_type=claimed or "unknown", reference="", status=ChargeStatus.PROCESSING,
                raw={"type": claimed, "object": str(obj.get("object") or "")[:40]})

        reference = str(obj.get("reference") or "")
        payment = Payment.objects.filter(provider=self.key, reference=reference).first() \
            if reference else None
        if payment is None:
            raise ProviderError("The webhook names no payment of ours.")

        try:
            confirmed = self.fetch_charge(payment.reference)
            status, amount, reason = confirmed.status, confirmed.amount, confirmed.failure_reason
        except (ProviderError, ServiceUnavailable):
            logger.warning("megapay_webhook_unconfirmed", extra={"reference": payment.reference})
            status, amount, reason = ChargeStatus.PROCESSING, None, ""

        payment_id = str(obj.get("id") or payment.provider_reference or "")[:60]
        return WebhookEventDTO(
            event_id=derive("megapay", payment_id, claimed, status.value),
            event_type=claimed or "payment.unknown",
            reference=payment.reference, provider_reference=payment_id,
            status=status, amount=amount, failure_reason=reason,
            # Small but replayable: parse_webhook_payload re-reads it.
            raw={"type": claimed, "data": {"object": "payment", "id": payment_id,
                                           "reference": payment.reference}},
        )

    def health_check(self) -> bool:
        return self.is_configured

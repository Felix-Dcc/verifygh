from __future__ import annotations

import logging
import time
from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from apps.payments import manual
from apps.payments.models import AWAITING_PAYMENT_STATUSES, Payment, PaymentStatus
from apps.payments.services import reconcile_payment

logger = logging.getLogger("verifygh.payments")


@shared_task(name="apps.payments.tasks.expire_stale_payments")
def expire_stale_payments() -> dict:
    """Close out prompts the user never approved - but ask the provider first.

    Marking a payment EXPIRED without checking would be how a real deposit gets
    lost: the user approved late, the webhook was dropped, and we wrote off a
    payment the provider actually collected.
    """
    now = timezone.now()
    # Every state that has not moved money, not just the original two. When the
    # OTP and handset-approval states were split out of PROCESSING, this filter
    # was left behind, and payments in those states became invisible to it:
    # never expired, and never asked about.
    stale = Payment.objects.filter(
        status__in=AWAITING_PAYMENT_STATUSES,
        expires_at__lt=now,
    )[:200]

    expired = 0
    recovered = 0

    for payment in stale:
        refreshed = reconcile_payment(payment)
        if refreshed.status == PaymentStatus.SUCCESS:
            recovered += 1
            continue
        if refreshed.status in AWAITING_PAYMENT_STATUSES:
            # Guarded on expires_at again, in the database: a payment held for
            # review while being checked has had its expiry cleared, and must
            # not be written off as expired.
            expired += Payment.objects.filter(pk=payment.pk, credited_at__isnull=True,
                                              expires_at__lt=now).update(
                status=PaymentStatus.EXPIRED,
                # Only what we know: the network may still confirm it, and
                # recheck_expired_payments credits it if it does.
                failure_reason=(
                    "The payment prompt expired before it was approved."
                    if payment.provider == manual.KEY else
                    "Your network has not confirmed this payment. If money left your account, "
                    "do not pay again: your wallet is credited automatically once it is confirmed."
                ),
                completed_at=now,
            )

    if expired or recovered:
        logger.info("payments_expiry_sweep", extra={"expired": expired, "recovered": recovered})
    return {"expired": expired, "recovered": recovered}


@shared_task(name="apps.payments.tasks.reconcile_recent_payments")
def reconcile_recent_payments(minutes: int = 120) -> dict:
    """Catch payments whose webhook never arrived."""
    since = timezone.now() - timedelta(minutes=minutes)
    # This sweep is what recovers a deposit whose webhook was dropped. Leaving
    # the OTP and handset-approval states out of it meant a customer who
    # approved late, and whose callback never arrived, would never be credited.
    pending = Payment.objects.filter(
        status__in=AWAITING_PAYMENT_STATUSES,
        created_at__gte=since,
    )[:200]

    checked = 0
    credited = 0
    for payment in pending:
        checked += 1
        if reconcile_payment(payment).status == PaymentStatus.SUCCESS:
            credited += 1

    logger.info("payments_reconciled", extra={"checked": checked, "credited": credited})
    return {"checked": checked, "credited": credited}


@shared_task(name="apps.payments.tasks.recheck_expired_payments")
def recheck_expired_payments(days: int = 7, parts: int = 1) -> dict:
    """Credit payments the provider confirms after we marked them expired.

    22-23 Dec 2026: MojoPay left every Telecel top-up "processing" for over a
    day, and settled the first ones only once asked again. We stopped asking after
    15 minutes, so customers who had paid saw "expired" and no money.

    Run every minute with `parts=30`, each payment gets its own minute and is
    asked about twice an hour. Asking about all of them at once used up SENDI's
    request limit, and it refused customers' new top-ups (31 Dec 2026).
    """
    started = time.monotonic()
    now = timezone.now()
    expired = Payment.objects.filter(
        status=PaymentStatus.EXPIRED, credited_at__isnull=True,
        created_at__gte=now - timedelta(days=days),
    ).exclude(provider=manual.KEY).order_by("-created_at")
    due = [pk for pk in expired.values_list("pk", flat=True)
           if pk.int % parts == now.minute % parts]

    checked = 0
    credited = 0
    # shortcut: newest 20 a run, raise `parts` (to 60 at most) past ~400 expired a week
    for payment in expired.filter(pk__in=due[:20]):
        # A provider that hangs must not hold one of the two worker slots.
        if time.monotonic() - started > 20:
            break
        checked += 1
        if reconcile_payment(payment).status == PaymentStatus.SUCCESS:
            credited += 1

    logger.info("expired_payments_rechecked",
                extra={"checked": checked, "due": len(due), "credited": credited})
    return {"checked": checked, "credited": credited}


@shared_task(name="apps.payments.tasks.retry_failed_webhooks")
def retry_failed_webhooks(limit: int = 100) -> dict:
    """Finish applying verified callbacks that were recorded but never applied.

    This is the safety net behind the safety net. A provider retries a handful
    of times and then gives up; without this, a transient database error during
    one webhook would leave a customer permanently uncredited.
    """
    from apps.payments.models import PaymentWebhookEvent
    from apps.payments.services import UNPARSED_EVENT_TYPE, replay_failed_webhook

    stuck = (
        PaymentWebhookEvent.objects.filter(processed=False, signature_valid=True)
        .exclude(event_type=UNPARSED_EVENT_TYPE)  # needs a human, not a retry
        .order_by("created_at")[:limit]
    )

    replayed = 0
    failed = 0
    for record in stuck:
        if replay_failed_webhook(record):
            replayed += 1
        else:
            failed += 1

    if replayed or failed:
        logger.warning(
            "failed_webhooks_swept", extra={"replayed": replayed, "still_failing": failed}
        )
    return {"replayed": replayed, "still_failing": failed}

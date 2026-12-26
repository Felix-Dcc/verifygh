"""Automatic bans for payment-prompt fraud.

From 24 Dec 2026 hundreds of new accounts used top-ups to send Mobile Money
prompts to strangers. Each rule below was run over every top-up made up to
26 Dec 2026: together they catch the attack accounts and no customer who ever
paid. Rerun that check before loosening a number.

Addresses are blocked for new accounts only. These are mobile carrier
addresses, shared by strangers, and paying customers were on 20 of them.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from apps.accounts.constants import AdminPermission
from apps.accounts.services import suspend_user
from apps.audit.models import AdminAction
from apps.audit.services import record_audit
from apps.common.errors import AccountSuspended, LimitExceeded
from apps.notifications.staff import alert_staff
from apps.orders.models import Order
from apps.payments.models import Payment, PaymentStatus

logger = logging.getLogger("verifygh.payments.fraud")

#: How every fraud ban's reason starts: the address block looks for it.
REASON = "Prompt fraud:"
WINDOW = timedelta(days=1)
#: Banned accounts seen on an address before new accounts there are refused.
BANNED_ACCOUNTS_PER_IP = 2


def _is_trusted(user) -> bool:
    """Has paid, has bought, or was unbanned by staff: never banned here again."""
    return (
        Payment.objects.filter(user=user, status=PaymentStatus.SUCCESS).exists()
        or Order.objects.filter(user=user).exists()
        or AdminAction.objects.filter(action="USER_UNSUSPEND", target_id=str(user.pk)).exists()
    )


def screen_deposit(*, user, amount: Decimal, phone: str, request=None) -> None:
    """Ban the account, or refuse the address, before this top-up prompts anyone."""
    if _is_trusted(user):
        return
    ip = getattr(request, "client_ip", None) or None
    since = timezone.now() - WINDOW

    # Nobody untrusted has a successful payment, so every earlier try is unpaid.
    tries = [*Payment.objects.filter(user=user, created_at__gte=since).exclude(provider="manual")
             .values_list("amount", "phone", "ip_address"), (amount, phone, ip)]
    large = [number for value, number, _ in tries if value >= 100]
    if (len(large) >= 3 and len(set(large)) >= 2) or \
            len({number for value, number, _ in tries if value > 30}) >= 3:
        _ban(user, tries, request)
        raise AccountSuspended()

    if ip and Payment.objects.filter(
        ip_address=ip, created_at__gte=since, user__is_suspended=True,
        user__suspension_reason__startswith=REASON,
    ).values("user").distinct().count() >= BANNED_ACCOUNTS_PER_IP:
        logger.warning("deposit_ip_blocked", extra={"user_id": str(user.pk), "ip": ip})
        raise LimitExceeded(
            "New accounts cannot top up from this network right now. Try another connection, "
            "or contact support and we will help.",
            code="NETWORK_BLOCKED",
        )


def _ban(user, tries, request) -> None:
    ips = sorted({str(ip) for _, _, ip in tries if ip})
    numbers = len({number for _, number, _ in tries})
    reason = (f"{REASON} {len(tries)} unpaid top-ups to {numbers} phone numbers in 24 hours, "
              f"from {', '.join(ips) or 'an unknown address'}. Banned automatically.")
    with transaction.atomic():
        suspend_user(user, reason)
        record_audit(actor=None, action="USER_AUTO_BANNED", target=user, request=request,
                     metadata={"reason": reason, "ip_addresses": ips})
        alert_staff(
            permission=AdminPermission.USER_SUSPEND, event="STAFF_FRAUD_BAN",
            title="Account banned for prompt fraud",
            body=f"{user.email}: {reason} More bans may follow; this alert is sent at most "
                 "once an hour.",
            link="/admin/users", reference=str(user.pk),
            # In-app only: an attack must not spend the email allowance.
            email=False, cooldown_key="fraud-ban", cooldown_seconds=3600,
        )
    logger.warning("fraud_account_banned", extra={"user_id": str(user.pk), "ips": ips})

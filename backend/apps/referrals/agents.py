"""Agents: cash commission - a share of the gross profit on what an agent's
referred customers buy.

Commission is never written from inside a purchase or a refund. `sync` reads
the sales that already exist and brings the commission rows up to date: a row
for each delivered, unrefunded, cash-paid sale by a customer the agent
referred, and a reversal for any row whose sale was refunded afterwards. It is
idempotent - the unique (kind, source) constraint allows one row per sale - and
runs whenever commission is read or an agent is changed, so the money paths in
orders and rentals stay exactly as they were.

What an agent is owed is the EARNED rows less the payouts staff recorded.
"""

from __future__ import annotations

import logging
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Sum
from django.utils import timezone

from apps.accounts.constants import AdminPermission, MomoNetwork
from apps.accounts.phone import format_local
from apps.adminapi.earnings import EARNING
from apps.audit.services import record_admin_action, record_audit
from apps.common.errors import Conflict, ValidationFailed
from apps.common.money import format_ghs, quantize
from apps.orders.models import Order
from apps.referrals.models import (
    Agent,
    AgentCommission,
    AgentPayout,
    CommissionKind,
    CommissionStatus,
    Referral,
    ReferralStatus,
    RiskKind,
)
from apps.rentals.models import (
    DELIVERED_RENTAL_STATUSES,
    ExtensionStatus,
    Rental,
    RentalExtension,
)

logger = logging.getLogger("verifygh.agents")

ZERO = Decimal("0.00")

#: Sign-up evidence that the "customer" is the agent: no commission on an
#: agent's own second account. A referral staff rejected earns nothing either.
#: The other flags (a busy hour, a shared shop phone) are not about identity
#: and do not stop commission.
_SAME_PERSON = [RiskKind.SHARED_EMAIL, RiskKind.EMAIL_ALIAS, RiskKind.SHARED_PHONE,
                RiskKind.SHARED_DEVICE]


def default_percent() -> Decimal:
    return quantize(settings.VERIFYGH["AGENT_COMMISSION_PERCENT"])


def _sales(kind: str):
    """(queryset of sales that still stand, lookup to the buyer, reference field)."""
    if kind == CommissionKind.ORDER:
        # A refund on a delivered order leaves its status alone, hence the amount.
        return (Order.objects.filter(status__in=EARNING, refunded_amount=ZERO),
                "user", "reference")
    if kind == CommissionKind.RENTAL:
        return (Rental.objects.filter(status__in=DELIVERED_RENTAL_STATUSES),
                "user", "reference")
    return (RentalExtension.objects.filter(status=ExtensionStatus.COMPLETED),
            "rental__user", "rental__reference")


def _lock(agent: Agent) -> Agent:
    return Agent.objects.select_for_update().get(pk=agent.pk)


@transaction.atomic
def sync(agent: Agent) -> None:
    """Bring one agent's commission rows up to date with their customers' sales."""
    agent = _lock(agent)

    for kind in CommissionKind.values:
        standing, buyer, reference = _sales(kind)

        earned = AgentCommission.objects.filter(
            agent=agent, kind=kind, status=CommissionStatus.EARNED)
        still_standing = standing.filter(pk__in=earned.values("source_id")).values("pk")
        earned.exclude(source_id__in=still_standing).update(
            status=CommissionStatus.REVERSED, reversed_at=timezone.now())

        if not agent.is_active:
            continue
        customers = (Referral.objects.filter(referrer=agent.user_id)
                     .exclude(status=ReferralStatus.REJECTED)
                     .exclude(risk_flags__kind__in=_SAME_PERSON).values("referred_user"))
        new_sales = (
            standing.filter(**{f"{buyer}__in": customers},
                            created_at__gte=agent.active_since, cash_amount__gt=ZERO)
            .exclude(pk__in=AgentCommission.objects.filter(kind=kind).values("source_id"))
            .values_list("pk", f"{buyer}_id", reference, "cash_amount", "price",
                         "provider_cost", "exchange_rate")
        )
        AgentCommission.objects.bulk_create(
            [
                AgentCommission(
                    agent=agent, customer_id=customer_id, kind=kind, source_id=pk,
                    source_reference=source_reference, base_amount=cash,
                    percent=agent.commission_percent,
                    amount=quantize(_profit(cash, price, cost, rate)
                                    * agent.commission_percent / Decimal("100")),
                )
                for pk, customer_id, source_reference, cash, price, cost, rate in new_sales
            ],
            # Two syncs at once would each see the sale as new; the constraint
            # keeps one row.
            ignore_conflicts=True,
        )


def _profit(cash, price, cost, rate) -> Decimal:
    """Gross profit (price less provider cost in GHS) on the cash-paid part of a sale.

    Promotional credit earns nothing, so a sale paid partly with it earns the
    cash share of the profit. A sale at a loss earns nothing.
    """
    if not price:
        return ZERO
    profit = (price - cost * rate) * cash / price
    return max(profit, ZERO)


def sync_all() -> None:
    for agent in Agent.objects.all():
        sync(agent)


def totals(agent: Agent) -> dict:
    """What the agent earned, was paid and is still owed. Call `sync` first."""
    rows = AgentCommission.objects.filter(agent=agent, status=CommissionStatus.EARNED)
    figures = rows.aggregate(earned=Sum("amount"), sales=Count("pk"), volume=Sum("base_amount"))
    earned = figures["earned"] or ZERO
    paid = AgentPayout.objects.filter(agent=agent).aggregate(total=Sum("amount"))["total"] or ZERO
    return {
        "customers": Referral.objects.filter(referrer=agent.user_id).count(),
        "sales": figures["sales"],
        "sales_volume": str(quantize(figures["volume"] or ZERO)),
        "earned": str(quantize(earned)),
        "paid": str(quantize(paid)),
        # Negative when a paid-for sale was refunded later: it comes off the
        # agent's next earnings.
        "balance": str(quantize(earned - paid)),
    }


def _check_percent(percent) -> Decimal:
    percent = quantize(percent)
    if percent < ZERO or percent > Decimal("100.00"):
        raise ValidationFailed("Commission must be between 0% and 100%.")
    return percent


def _tell(user, title: str, body: str) -> None:
    from apps.notifications.models import NotificationEvent
    from apps.notifications.services import notify

    notify(user, event=NotificationEvent.ADMIN_MESSAGE, title=title, body=body,
           metadata={"link": "/agent"})


@transaction.atomic
def register(*, user, percent=None, payout_details: str = "", admin, request=None) -> Agent:
    if Agent.objects.filter(user=user).exists():
        raise Conflict("That person is already an agent.")
    if user.is_suspended or not user.is_active:
        raise Conflict("A suspended account cannot be an agent.")
    percent = default_percent() if percent in (None, "") else _check_percent(percent)

    agent = Agent.objects.create(
        user=user, commission_percent=percent, active_since=timezone.now(),
        payout_details=payout_details.strip()[:120], created_by=admin,
    )
    record_admin_action(
        admin=admin, action="AGENT_REGISTER", target=agent, reason="Registered as an agent",
        after={"user": str(user.pk), "commission_percent": str(percent)}, request=request,
    )
    _tell(user, "You are now a VerifyGH agent",
          f"You earn {percent}% of our profit on every number your customers buy. Share your link "
          "from the Agent page.")
    return agent


@transaction.atomic
def update(agent: Agent, *, percent=None, is_active=None, payout_details=None,
           admin, request=None) -> Agent:
    # Settle everything sold so far at the old rate and the old on/off state first.
    sync(agent)
    agent = _lock(agent)
    before = {"commission_percent": str(agent.commission_percent),
              "is_active": agent.is_active, "payout_details": agent.payout_details}

    if percent is not None:
        agent.commission_percent = _check_percent(percent)
    if payout_details is not None:
        payout_details = str(payout_details).strip()[:120]
        if payout_details != agent.payout_details:
            agent.payout_details = payout_details
            agent.payout_phone = agent.payout_name = agent.payout_network = ""
    if is_active is not None and bool(is_active) != agent.is_active:
        agent.is_active = bool(is_active)
        if agent.is_active:
            agent.active_since = timezone.now()
    agent.save()

    record_admin_action(
        admin=admin, action="AGENT_UPDATE", target=agent, reason="Agent details changed",
        before=before,
        after={"commission_percent": str(agent.commission_percent),
               "is_active": agent.is_active, "payout_details": agent.payout_details},
        request=request,
    )
    return agent


@transaction.atomic
def save_payout_details(agent: Agent, *, phone: str, name: str, network: str,
                        request_payout: bool = False, request=None) -> Agent:
    """The agent says where to be paid and, with `request_payout`, asks for what is owed."""
    sync(agent)
    agent = _lock(agent)
    before = agent.payout_details

    agent.payout_phone, agent.payout_name, agent.payout_network = phone, name, network
    agent.payout_details = f"{MomoNetwork(network).label} {format_local(phone)}, {name}"
    if request_payout:
        owed = Decimal(totals(agent)["balance"])
        if owed <= ZERO:
            raise ValidationFailed("You have no commission to be paid yet.")
        if agent.payout_requested_at:
            raise Conflict("You have already asked for a payout. We will pay you soon.")
        agent.payout_requested_at = timezone.now()
    agent.save()

    if agent.payout_details != before:
        record_audit(actor=agent.user, action="AGENT_PAYOUT_DETAILS", target=agent, request=request,
                     metadata={"before": before, "after": agent.payout_details})
        if before:
            # By email too: someone inside the account could be redirecting the money.
            _tell_payout_details_changed(agent)
    if request_payout:
        from apps.notifications.staff import alert_staff

        # No number here: the agent can still change it, and the admin shows the current one.
        alert_staff(
            permission=AdminPermission.WALLET_ADJUST, event="STAFF_AGENT_PAYOUT",
            title=f"Agent payout requested: {format_ghs(owed)}",
            body=f"{agent.user.email} asked to be paid their commission. Send it to the mobile "
                 "money details shown in Admin > Agents, then record the payout.",
            link="/admin/agents", reference=str(agent.pk),
        )
    return agent


def _tell_payout_details_changed(agent: Agent) -> None:
    from apps.notifications.models import Channel, NotificationEvent
    from apps.notifications.services import notify

    details, user = agent.payout_details, agent.user
    transaction.on_commit(lambda: notify(
        user, event=NotificationEvent.SECURITY_ALERT, title="Your payout details were changed",
        body=f"Your commission will now be sent to {details}. If this was not you, change your "
             "password and message support straight away.",
        channels=(Channel.IN_APP, Channel.EMAIL), metadata={"link": "/agent"},
    ))


@transaction.atomic
def record_payout(agent: Agent, *, amount, reference: str, note: str = "",
                  admin, request=None) -> AgentPayout:
    """Record commission staff already sent by mobile money. Moves no money itself."""
    sync(agent)
    agent = _lock(agent)
    amount = quantize(amount)
    reference = reference.strip()
    if amount <= ZERO:
        raise ValidationFailed("Enter the amount you sent.")
    if not reference:
        raise ValidationFailed("Enter the mobile money transaction ID.")
    owed = Decimal(totals(agent)["balance"])
    if amount > owed:
        raise ValidationFailed(f"That is more than the {format_ghs(owed)} this agent is owed.")

    payout = AgentPayout.objects.create(
        agent=agent, amount=amount, reference=reference[:80], note=note.strip()[:255],
        paid_by=admin,
    )
    agent.payout_requested_at = None
    agent.save()
    record_admin_action(
        admin=admin, action="AGENT_PAYOUT", target=agent,
        reason=note.strip() or "Commission paid by mobile money",
        before={"balance": str(owed)},
        after={"amount": str(amount), "reference": payout.reference,
               "balance": str(quantize(owed - amount))},
        request=request,
    )
    logger.info("agent_payout_recorded", extra={"agent": str(agent.pk), "amount": str(amount)})
    _tell(agent.user, f"Commission paid: {format_ghs(amount)}",
          f"We sent {format_ghs(amount)} to your mobile money. Transaction ID: "
          f"{payout.reference}.")
    return payout

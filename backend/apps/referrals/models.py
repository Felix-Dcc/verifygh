"""Referral programme: codes, attributions, rewards and risk flags.

Four tables, no duplication of the user or the wallet:

* `ReferralCode`   - one per user, the thing they share.
* `Referral`       - one per *referred* user, created at registration. Its
                     uniqueness is what stops a second referrer being attached
                     later.
* `ReferralReward` - one per referral, pointing at the ledger entry that
                     actually granted the credit. Its uniqueness is what stops
                     a second reward.
* `ReferrerReward` - the inviter's own credit, one per referral, paid once the
                     friend has topped up, been welcomed and bought a number
                     partly with their own money.
* `ReferralRiskFlag` - why a referral was held or rejected, kept out of the
                     customer-facing API.

The money itself lives where all money lives: the wallet ledger.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import F, Q

from apps.accounts.constants import MomoNetwork
from apps.common.models import BaseModel


class ReferralStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    ELIGIBLE = "ELIGIBLE", "Eligible"
    REWARDED = "REWARDED", "Rewarded"
    REJECTED = "REJECTED", "Rejected"
    FRAUD_FLAGGED = "FRAUD_FLAGGED", "Flagged for fraud review"


#: Statuses a referral can never leave on its own. An admin can still act.
TERMINAL_REFERRAL_STATUSES = frozenset({ReferralStatus.REWARDED, ReferralStatus.REJECTED})


class RiskLevel(models.TextChoices):
    LOW = "LOW", "Low"
    MEDIUM = "MEDIUM", "Medium"
    HIGH = "HIGH", "High"


class RiskKind(models.TextChoices):
    SELF_REFERRAL = "SELF_REFERRAL", "Referrer and referred user are the same"
    SHARED_EMAIL = "SHARED_EMAIL", "Same email address as the referrer"
    SHARED_PHONE = "SHARED_PHONE", "Same phone number as the referrer"
    SHARED_DEVICE = "SHARED_DEVICE", "Same device as the referrer"
    SHARED_IP = "SHARED_IP", "Same IP address as the referrer"
    DUPLICATE_ACCOUNT = "DUPLICATE_ACCOUNT", "Looks like an existing user's second account"
    REFERRER_VELOCITY = "REFERRER_VELOCITY", "Unusually fast referral sign-ups"
    MONTHLY_LIMIT = "MONTHLY_LIMIT", "Referrer is at the monthly limit"
    REFERRER_SUSPENDED = "REFERRER_SUSPENDED", "Referrer is suspended"
    ALREADY_BONUSED = "ALREADY_BONUSED", "User already received a signup bonus"
    EMAIL_ALIAS = "EMAIL_ALIAS", "Same inbox as an existing account"


class ReferralProgram(BaseModel):
    """Programme configuration, editable by a super admin.

    Environment variables seed the first row; after that the database is the
    source of truth, so changing the bonus does not need a deploy. There is
    exactly one row.
    """

    SINGLETON_NAME = "default"

    name = models.CharField(max_length=32, unique=True, default=SINGLETON_NAME)
    is_enabled = models.BooleanField(default=True)
    #: The invited friend's welcome bonus. GH₵2 (14 Oct 2026, was 5): with the
    #: inviter's GH₵3, GH₵5 per paying friend - an average customer (2.2
    #: numbers at about GH₵4.31 profit each) then clearly pays it back.
    signup_bonus = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("2.00"))
    currency = models.CharField(max_length=3, default="GHS")
    #: Paid welcome bonuses per referrer per month; more wait for next month.
    #: 40 (14 Oct 2026, was 20), so one hour at the 40/hour speed limit fits.
    max_monthly_successful_referrals = models.PositiveIntegerField(default=40)
    #: Sign-ups from one referrer within an hour before the velocity flag.
    #: 40, not 5 (14 Oct 2026): a link posted in a busy WhatsApp group brings
    #: dozens in an hour, and the first-deposit rule now does the anti-farming
    #: work this flag used to.
    velocity_per_hour = models.PositiveIntegerField(default=40)
    require_email_verification = models.BooleanField(default=True)
    require_phone_verification = models.BooleanField(default=False)
    #: The welcome bonus waits for the friend's own money: a cash top-up of at
    #: least `min_first_deposit` in total. An email alone - instant with Google -
    #: was enough to farm it with throwaway accounts.
    require_first_deposit = models.BooleanField(default=True)
    min_first_deposit = models.DecimalField(max_digits=10, decimal_places=2,
                                            default=Decimal("10.00"))
    #: The inviter's credit, paid once the friend's first number - bought partly
    #: with cash - is complete. 0 turns it off.
    referrer_bonus = models.DecimalField(max_digits=10, decimal_places=2,
                                         default=Decimal("3.00"))
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="referral_program_updates",
    )

    class Meta:
        db_table = "referrals_program"
        constraints = [
            models.CheckConstraint(
                check=Q(signup_bonus__gte=Decimal("0.00")), name="referral_bonus_non_negative"
            ),
            models.CheckConstraint(
                check=Q(referrer_bonus__gte=Decimal("0.00")),
                name="referral_referrer_bonus_non_negative",
            ),
            models.CheckConstraint(
                check=Q(min_first_deposit__gte=Decimal("0.00")),
                name="referral_min_deposit_non_negative",
            ),
        ]

    def __str__(self) -> str:
        return f"ReferralProgram<{self.currency} {self.signup_bonus}>"

    @classmethod
    def load(cls) -> ReferralProgram:
        """The one row, created from settings the first time it is needed."""
        config = settings.VERIFYGH
        program, _ = cls.objects.get_or_create(
            name=cls.SINGLETON_NAME,
            defaults={
                "is_enabled": config["REFERRAL_PROGRAM_ENABLED"],
                "signup_bonus": Decimal(str(config["REFERRAL_SIGNUP_BONUS"])),
                "currency": config["CURRENCY"],
                "max_monthly_successful_referrals": config[
                    "REFERRAL_MAX_MONTHLY_SUCCESSFUL_REFERRALS"
                ],
                "require_phone_verification": config["REFERRAL_REQUIRE_PHONE_VERIFICATION"],
                "require_first_deposit": config["REFERRAL_REQUIRE_FIRST_DEPOSIT"],
                "min_first_deposit": Decimal(str(config["REFERRAL_MIN_FIRST_DEPOSIT"])),
                "referrer_bonus": Decimal(str(config["REFERRAL_REFERRER_BONUS"])),
            },
        )
        return program


class ReferralCode(BaseModel):
    """The code a user shares. One per user, and not theirs to choose.

    Random rather than sequential: a guessable code would let someone
    attribute their own sign-ups to a stranger, or enumerate the user base.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="referral_code"
    )
    code = models.CharField(max_length=16, unique=True, db_index=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "referrals_code"

    def __str__(self) -> str:
        return self.code

    @property
    def share_url(self) -> str:
        base = str(settings.VERIFYGH["FRONTEND_URL"]).rstrip("/")
        return f"{base}/register?ref={self.code}"


class Referral(BaseModel):
    """One referred user's attribution. Created during registration.

    `referred_user` is unique, so an account has exactly one referrer, for
    ever. There is no code path that reassigns it, and the database would
    refuse a second row anyway.
    """

    referrer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="referrals_made"
    )
    referred_user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="referral"
    )
    code = models.CharField(max_length=16, db_index=True)

    status = models.CharField(
        max_length=16, choices=ReferralStatus.choices, default=ReferralStatus.PENDING,
        db_index=True,
    )
    #: Customer-safe explanation of the current status. Never a fraud signal.
    reason = models.CharField(max_length=255, blank=True, default="")
    #: Internal detail for staff, including why something was flagged.
    staff_note = models.CharField(max_length=500, blank=True, default="")

    signup_ip = models.GenericIPAddressField(null=True, blank=True)
    device_fingerprint = models.CharField(max_length=64, blank=True, default="", db_index=True)
    risk_score = models.PositiveSmallIntegerField(default=0)

    eligible_at = models.DateTimeField(null=True, blank=True)
    rewarded_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="referrals_reviewed",
    )

    class Meta:
        db_table = "referrals_referral"
        ordering = ["-created_at"]
        constraints = [
            # Self-referral is impossible at the database level, not merely
            # checked in a service that someone could bypass later.
            models.CheckConstraint(
                check=~Q(referrer=F("referred_user")), name="referral_not_self"
            ),
            models.CheckConstraint(
                check=Q(status__in=[
                    "PENDING", "ELIGIBLE", "REWARDED", "REJECTED", "FRAUD_FLAGGED",
                ]),
                name="referral_status_valid",
            ),
        ]
        indexes = [
            models.Index(fields=["referrer", "status"]),
            models.Index(fields=["status", "-created_at"]),
        ]

    def __str__(self) -> str:
        return f"Referral<{self.code} {self.status}>"


class RewardStatus(models.TextChoices):
    ISSUED = "ISSUED", "Issued"
    REVERSED = "REVERSED", "Reversed"


class ReferralReward(BaseModel):
    """The promotional credit granted for a referral. One per referral, ever.

    `referral` is a OneToOne, so a second reward cannot be written even if two
    requests race past the service layer. `ledger_entry_id` points at the
    wallet ledger row that actually moved the credit - this table records the
    decision, the ledger records the money.
    """

    referral = models.OneToOneField(Referral, on_delete=models.PROTECT, related_name="reward")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="referral_rewards"
    )
    reference = models.CharField(max_length=40, unique=True, db_index=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default="GHS")

    status = models.CharField(
        max_length=10, choices=RewardStatus.choices, default=RewardStatus.ISSUED, db_index=True
    )
    ledger_entry_id = models.UUIDField(null=True, blank=True, db_index=True)
    reversal_entry_id = models.UUIDField(null=True, blank=True)
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="referral_rewards_reversed",
    )

    class Meta:
        db_table = "referrals_reward"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                check=Q(amount__gt=Decimal("0.00")), name="referral_reward_amount_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.reference} {self.currency} {self.amount}"


class ReferrerReward(BaseModel):
    """The inviter's promotional credit for one referral. One per referral, ever.

    Paid only after the friend has qualified for their own bonus and completed
    a number paid at least partly in cash - so it follows revenue, never a bare
    sign-up. The same three locks as the friend's reward stop a second one: a
    row lock on the referral, this OneToOne, and the ledger's idempotency key.
    """

    referral = models.OneToOneField(Referral, on_delete=models.PROTECT,
                                    related_name="referrer_reward")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="referrer_rewards"
    )
    reference = models.CharField(max_length=40, unique=True, db_index=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default="GHS")
    #: The friend's order that earned it.
    qualifying_order_id = models.UUIDField(null=True, blank=True)

    status = models.CharField(
        max_length=10, choices=RewardStatus.choices, default=RewardStatus.ISSUED, db_index=True
    )
    ledger_entry_id = models.UUIDField(null=True, blank=True, db_index=True)
    reversal_entry_id = models.UUIDField(null=True, blank=True)
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="referrer_rewards_reversed",
    )

    class Meta:
        db_table = "referrals_referrer_reward"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                check=Q(amount__gt=Decimal("0.00")), name="referrer_reward_amount_positive"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.reference} {self.currency} {self.amount}"


class ReferralRiskFlag(BaseModel):
    """Why a referral was held, flagged or rejected. Staff-only.

    A flag is a reason to look, not a punishment: a shared IP address alone
    never rejects anything, because homes, offices, schools and mobile
    networks all share addresses in Ghana.
    """

    referral = models.ForeignKey(Referral, on_delete=models.CASCADE, related_name="risk_flags")
    kind = models.CharField(max_length=24, choices=RiskKind.choices, db_index=True)
    level = models.CharField(max_length=6, choices=RiskLevel.choices, default=RiskLevel.LOW)
    detail = models.CharField(max_length=255, blank=True, default="")
    #: True when this flag alone is enough to withhold the reward.
    blocking = models.BooleanField(default=False)

    class Meta:
        db_table = "referrals_risk_flag"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["referral", "kind"], name="referral_risk_flag_unique"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} ({self.level})"


# ---------------------------------------------------------------------------
# Agents: people who earn a cash commission on what their referred customers buy
# ---------------------------------------------------------------------------


class Agent(BaseModel):
    """A user registered by staff to earn commission.

    Their channel is their ordinary referral link: every customer attributed to
    them by `Referral` earns them `commission_percent` of the cash that customer
    pays for delivered numbers. Commission is owed in cash and paid by staff
    outside the platform (mobile money), recorded as an `AgentPayout`.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="agent"
    )
    commission_percent = models.DecimalField(max_digits=5, decimal_places=2,
                                             default=Decimal("5.00"))
    is_active = models.BooleanField(default=True)
    #: Purchases made from here on earn. Reset when a paused agent is resumed,
    #: so nothing bought while they were paused is paid for afterwards.
    active_since = models.DateTimeField()
    #: Where staff send the money, e.g. "MTN 024 000 0000, Ama Mensah". Staff may
    #: type it; when the agent fills in the three fields below, it is built from them.
    payout_details = models.CharField(max_length=120, blank=True, default="")
    #: What the agent entered, E.164. Emptied when staff type something else above.
    payout_phone = models.CharField(max_length=16, blank=True, default="")
    payout_name = models.CharField(max_length=80, blank=True, default="")
    payout_network = models.CharField(max_length=10, choices=MomoNetwork.choices, blank=True,
                                      default="")
    #: Set when the agent asks to be paid, cleared when staff record a payout.
    payout_requested_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="agents_registered",
    )

    class Meta:
        db_table = "referrals_agent"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                check=Q(commission_percent__gte=Decimal("0.00"))
                & Q(commission_percent__lte=Decimal("100.00")),
                name="agent_commission_percent_range",
            ),
        ]

    def __str__(self) -> str:
        return f"Agent<{self.user_id} {self.commission_percent}%>"


class CommissionKind(models.TextChoices):
    ORDER = "ORDER", "Verification"
    RENTAL = "RENTAL", "Rental"
    EXTENSION = "EXTENSION", "Rental extension"


class CommissionStatus(models.TextChoices):
    EARNED = "EARNED", "Earned"
    #: The sale was refunded afterwards, so nothing is owed for it.
    REVERSED = "REVERSED", "Reversed"


class AgentCommission(BaseModel):
    """What one sale earned an agent. One per sale, ever.

    The rate is frozen here, so changing an agent's rate never rewrites what
    they already earned.
    """

    agent = models.ForeignKey(Agent, on_delete=models.PROTECT, related_name="commissions")
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="agent_commissions"
    )
    kind = models.CharField(max_length=10, choices=CommissionKind.choices)
    #: The order, rental or extension that earned it.
    source_id = models.UUIDField()
    source_reference = models.CharField(max_length=40, blank=True, default="")
    #: The cash the customer paid; promotional credit earns nothing.
    base_amount = models.DecimalField(max_digits=12, decimal_places=2)
    percent = models.DecimalField(max_digits=5, decimal_places=2)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="GHS")
    status = models.CharField(max_length=10, choices=CommissionStatus.choices,
                              default=CommissionStatus.EARNED, db_index=True)
    reversed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "referrals_agent_commission"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["kind", "source_id"],
                                    name="agent_commission_one_per_sale"),
            models.CheckConstraint(check=Q(amount__gte=Decimal("0.00")),
                                   name="agent_commission_amount_non_negative"),
        ]
        indexes = [models.Index(fields=["agent", "status"])]

    def __str__(self) -> str:
        return f"{self.kind} {self.source_reference} {self.amount} [{self.status}]"


class AgentPayout(BaseModel):
    """Commission staff sent to an agent outside the platform."""

    agent = models.ForeignKey(Agent, on_delete=models.PROTECT, related_name="payouts")
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="GHS")
    #: The mobile-money transaction ID, so a payout can be traced.
    reference = models.CharField(max_length=80)
    note = models.CharField(max_length=255, blank=True, default="")
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="agent_payouts_made",
    )

    class Meta:
        db_table = "referrals_agent_payout"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(check=Q(amount__gt=Decimal("0.00")),
                                   name="agent_payout_amount_positive"),
        ]

    def __str__(self) -> str:
        return f"Payout {self.currency} {self.amount} ({self.reference})"

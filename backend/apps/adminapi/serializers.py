from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from apps.accounts.constants import STAFF_ROLES, Role
from apps.accounts.models import User
from apps.audit.models import AdminAction, AuditLog, SuspiciousActivity
from apps.catalog.models import Country, ProviderService, Service
from apps.common.permissions import can_see_costs
from apps.orders.models import Order, Refund
from apps.payments.models import Payment
from apps.pricing.models import ExchangeRate, PricingRule


class AdminUserSerializer(serializers.ModelSerializer):
    balance = serializers.SerializerMethodField()
    promo_balance = serializers.SerializerMethodField()
    order_count = serializers.IntegerField(read_only=True, default=0)
    open_flags = serializers.IntegerField(read_only=True, default=0)
    #: An invited staff member who has not chosen a password yet.
    invite_pending = serializers.SerializerMethodField()
    #: A customer account that once held staff access, so it may be re-added.
    former_staff = serializers.SerializerMethodField()
    #: Whether the account has chosen a password (never the password itself).
    has_password = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id", "email", "full_name", "phone", "role", "is_active", "is_suspended",
            "suspension_reason", "is_email_verified", "is_phone_verified", "risk_score",
            "balance", "promo_balance", "order_count", "open_flags", "invite_pending",
            "former_staff", "has_password", "is_two_factor_enabled",
            "last_login", "created_at",
        ]
        read_only_fields = fields

    def get_has_password(self, obj: User) -> bool:
        return obj.has_usable_password()

    def get_former_staff(self, obj: User) -> bool:
        from apps.accounts.constants import Role
        from apps.accounts.staff import was_staff

        if obj.role != Role.USER:
            return False
        history = self.context.get("staff_history")
        return str(obj.pk) in history if history is not None else was_staff(obj)

    def get_invite_pending(self, obj: User) -> bool:
        from apps.accounts.staff import invite_pending

        return invite_pending(obj)

    def get_balance(self, obj: User) -> str:
        wallet = getattr(obj, "wallet", None)
        return str(wallet.balance) if wallet else "0.00"

    def get_promo_balance(self, obj: User) -> str:
        """Promotional credit, shown apart from cash so staff never confuse the two."""
        wallet = getattr(obj, "wallet", None)
        return str(wallet.promo_balance) if wallet else "0.00"


class SuspendUserSerializer(serializers.Serializer):
    """Suspension always carries a reason - it is shown to the user and audited."""

    reason = serializers.CharField(max_length=500, min_length=5)


class ChangeRoleSerializer(serializers.Serializer):
    """A super admin's role change. Always audited, always with a reason."""

    role = serializers.ChoiceField(choices=Role.choices)
    reason = serializers.CharField(max_length=500, min_length=5)


class InviteStaffSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    full_name = serializers.CharField(max_length=150, min_length=2)
    role = serializers.ChoiceField(choices=[(r, Role(r).label) for r in STAFF_ROLES])
    reason = serializers.CharField(max_length=500, min_length=5)

    def validate_email(self, value: str) -> str:
        return value.strip().lower()


class ChangeEmailSerializer(serializers.Serializer):
    """Correcting a mistyped, unverified address. Typed twice, and audited."""

    new_email = serializers.EmailField(max_length=254)
    confirm_email = serializers.CharField(max_length=254)
    reason = serializers.CharField(max_length=500, min_length=5)

    def validate_new_email(self, value: str) -> str:
        return value.strip().lower()

    def validate(self, attrs):
        if attrs["confirm_email"].strip().lower() != attrs["new_email"]:
            raise serializers.ValidationError({"confirm_email": "The two emails do not match."})
        return attrs


class WalletAdjustmentSerializer(serializers.Serializer):
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0.01")
    )
    direction = serializers.ChoiceField(choices=["CREDIT", "DEBIT"])
    reason = serializers.CharField(max_length=500, min_length=5)


class HidesCostsMixin:
    """Blank provider cost, FX and margin for staff without PRICING_VIEW.

    SUPPORT can read orders and rentals (ORDER_VIEW) but not what they cost us:
    that is PRICING_VIEW's, as on the pricing and funding pages. Without a
    request in the context nothing says who is looking, so the costs are hidden.
    """

    cost_fields: tuple[str, ...] = ()

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        if not can_see_costs(getattr(request, "user", None)):
            for name in self.cost_fields:
                if name in data:
                    data[name] = None
        return data


class AdminOrderSerializer(HidesCostsMixin, serializers.ModelSerializer):
    cost_fields = ("provider_cost", "provider_currency", "exchange_rate", "price_breakdown")

    user_email = serializers.CharField(source="user.email", read_only=True)
    user_id = serializers.UUIDField(source="user.id", read_only=True)
    service_name = serializers.CharField(source="service.name", read_only=True)
    service_icon = serializers.CharField(source="service.icon_url", read_only=True)
    country_code = serializers.CharField(source="country.code", read_only=True)
    country_dial_code = serializers.CharField(source="country.dial_code", read_only=True)
    provider_name = serializers.CharField(source="provider.name", read_only=True)
    has_code = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            "id", "reference", "user_id", "user_email", "service_name", "service_icon",
            "country_code", "country_dial_code", "provider_name", "provider_order_id",
            "phone_number", "price", "currency",
            "provider_cost", "provider_currency", "exchange_rate", "status", "refund_status",
            "refunded_amount",
            "failure_reason", "has_code", "expires_at", "completed_at", "created_at",
            # The full pricing snapshot frozen at purchase: provider cost, the
            # pricing FX rate, markup, any override, gross profit and margin.
            "price_breakdown",
        ]
        read_only_fields = fields

    def get_has_code(self, obj: Order) -> bool:
        """Whether a code arrived - never the code itself.

        Admins can see that verification succeeded without being able to read
        the one-time code from a list view.
        """
        return bool(obj.verification_code)


class AdminRefundSerializer(serializers.ModelSerializer):
    order_reference = serializers.CharField(source="order.reference", read_only=True)
    issued_by_email = serializers.CharField(source="issued_by.email", read_only=True)

    class Meta:
        model = Refund
        fields = [
            "id", "reference", "order_reference", "amount", "currency", "reason", "note",
            "status", "is_automatic", "issued_by_email", "provider_refund_requested",
            "provider_refund_accepted", "completed_at", "created_at",
        ]
        read_only_fields = fields


class IssueRefundSerializer(serializers.Serializer):
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, min_value=Decimal("0.01")
    )
    reason = serializers.CharField(max_length=500, min_length=5)


class AdminPaymentSerializer(serializers.ModelSerializer):
    user_email = serializers.CharField(source="user.email", read_only=True)

    class Meta:
        model = Payment
        fields = [
            "id", "reference", "user_email", "provider", "provider_reference", "amount",
            "currency", "network", "status", "failure_reason", "credited_at",
            "completed_at", "created_at",
        ]
        read_only_fields = fields


class AdminPaymentDetailSerializer(AdminPaymentSerializer):
    """Everything support needs to answer "why did this deposit fail?".

    Built after a Telecel report took a database session to diagnose: the
    customer's number was ported, their network choice had been overridden, and
    Paystack had asked for a code that never arrived. Every one of those facts
    is on this view now.

    Deliberately absent: the full phone number, the one-time code (it is never
    stored), and any credential. `phone_suffix` is enough to confirm a caller is
    who they say they are.
    """

    network_label = serializers.CharField(source="get_network_display", read_only=True)
    phone_suffix = serializers.SerializerMethodField()
    network_source = serializers.SerializerMethodField()
    prefix_network = serializers.SerializerMethodField()
    provider_status_initial = serializers.SerializerMethodField()
    provider_status_latest = serializers.SerializerMethodField()
    provider_checked_at = serializers.SerializerMethodField()
    webhook_events = serializers.SerializerMethodField()

    class Meta(AdminPaymentSerializer.Meta):
        fields = AdminPaymentSerializer.Meta.fields + [
            "network_label", "phone_suffix", "instructions", "otp_attempts", "expires_at",
            "network_source", "prefix_network",
            "provider_status_initial", "provider_status_latest", "provider_checked_at",
            "webhook_events",
        ]
        read_only_fields = fields

    def get_phone_suffix(self, obj) -> str:
        return f"***{obj.phone[-4:]}" if obj.phone else ""

    def _meta(self, obj, key):
        return (obj.metadata or {}).get(key, "")

    def get_network_source(self, obj) -> str:
        return self._meta(obj, "network_source")

    def get_prefix_network(self, obj) -> str:
        return self._meta(obj, "prefix_network")

    def get_provider_status_initial(self, obj) -> str:
        return self._meta(obj, "provider_status_initial")

    def get_provider_status_latest(self, obj) -> str:
        return self._meta(obj, "provider_status_latest")

    def get_provider_checked_at(self, obj) -> str:
        return self._meta(obj, "provider_checked_at")

    def get_webhook_events(self, obj) -> list[dict]:
        # Payload and headers stay out: they are raw provider data, and the
        # signature header is not something to put on a support screen.
        return [
            {
                "event_type": event.event_type,
                "signature_valid": event.signature_valid,
                "processed": event.processed,
                "processing_error": (event.processing_error or "")[:200],
                "received_at": event.created_at,
            }
            for event in obj.webhook_events.order_by("created_at")
        ]


class AdminServiceSerializer(serializers.ModelSerializer):
    offering_count = serializers.IntegerField(read_only=True, default=0)
    available_count = serializers.IntegerField(read_only=True, default=0)
    marketplace_offerings = serializers.IntegerField(read_only=True, default=0)
    has_uploaded_logo = serializers.SerializerMethodField()
    bundled_icon_url = serializers.SerializerMethodField()

    def get_has_uploaded_logo(self, obj) -> bool:
        return bool(obj.logo_content_type)

    def get_bundled_icon_url(self, obj) -> str:
        from apps.catalog.presentation import bundled_icon_url

        return bundled_icon_url(obj.slug, obj.name)

    def validate_icon_url(self, value: str) -> str:
        from apps.catalog.logos import validate_icon_url

        return validate_icon_url(value)

    class Meta:
        model = Service
        fields = [
            "id", "slug", "name", "category", "description", "accent_color", "icon_url",
            "has_uploaded_logo", "bundled_icon_url", "logo_domain", "logo_reviewed_at",
            "aliases", "is_popular", "popular_rank",
            "is_enabled", "is_maintenance", "maintenance_note", "supports_sms",
            "supports_voice", "display_order", "offering_count", "available_count",
            "marketplace_offerings",
        ]
        read_only_fields = ["id", "slug", "offering_count", "available_count",
                            "marketplace_offerings", "has_uploaded_logo", "bundled_icon_url",
                            "logo_domain", "logo_reviewed_at"]


class AdminCountrySerializer(serializers.ModelSerializer):
    class Meta:
        model = Country
        fields = ["id", "code", "name", "dial_code", "flag_emoji", "is_enabled",
                  "display_order"]
        read_only_fields = ["id", "code"]


class AdminOfferingSerializer(serializers.ModelSerializer):
    """Provider cost next to customer price, so margin is visible at a glance."""

    service_name = serializers.CharField(source="service.name", read_only=True)
    service_slug = serializers.CharField(source="service.slug", read_only=True)
    service_icon = serializers.CharField(source="service.icon_url", read_only=True)
    country_code = serializers.CharField(source="country.code", read_only=True)
    provider_name = serializers.CharField(source="provider.name", read_only=True)
    customer_price = serializers.SerializerMethodField()
    margin = serializers.SerializerMethodField()
    base_cost = serializers.SerializerMethodField()
    cost_floor = serializers.SerializerMethodField()
    pricing_rule_name = serializers.SerializerMethodField()
    pricing_error = serializers.SerializerMethodField()

    class Meta:
        model = ProviderService
        fields = [
            "id", "provider_name", "service_name", "service_slug", "service_icon", "country_code",
            "provider_service_code", "cost_amount", "cost_currency", "base_cost", "cost_floor",
            "customer_price", "margin", "pricing_rule_name", "pricing_error", "is_enabled",
            "is_available", "available_count", "supports_sms", "supports_voice",
            "ttl_minutes", "last_synced_at", "price_updated_at",
        ]
        # Only is_enabled is an admin decision. Everything else describes what
        # the provider sells and comes from catalog sync; letting an admin
        # rewrite provider_service_code would change what is bought upstream
        # while the customer still sees the old service.
        read_only_fields = [
            "id", "provider_name", "service_name", "service_slug", "country_code",
            "provider_service_code", "cost_amount", "cost_currency", "customer_price",
            "margin", "pricing_error", "is_available", "available_count", "supports_sms",
            "supports_voice", "ttl_minutes", "last_synced_at",
        ]

    def _quote(self, obj: ProviderService):
        cached = getattr(obj, "_admin_quote", None)
        if cached is not None:
            return cached
        from apps.pricing.engine import NoPricingRule, quote_for_offering

        try:
            quote = quote_for_offering(obj)
        except (NoPricingRule, Exception):  # noqa: B014 - surfaced, not swallowed
            quote = None
        obj._admin_quote = quote
        return quote

    def get_customer_price(self, obj) -> str | None:
        quote = self._quote(obj)
        return str(quote.customer_price) if quote else None

    def get_margin(self, obj) -> str | None:
        quote = self._quote(obj)
        return str(quote.margin) if quote else None

    def get_base_cost(self, obj) -> str | None:
        """Provider cost converted to cedis at the current rate."""
        quote = self._quote(obj)
        return str(quote.base_cost) if quote else None

    def get_cost_floor(self, obj) -> str | None:
        quote = self._quote(obj)
        return quote.applied.get("cost_floor") if quote else None

    def get_pricing_rule_name(self, obj) -> str:
        quote = self._quote(obj)
        return quote.pricing_rule_name if quote else ""

    def get_pricing_error(self, obj) -> str:
        return "" if self._quote(obj) else "Could not price this offering."


class PricingRuleSerializer(serializers.ModelSerializer):
    service_slug = serializers.CharField(source="service.slug", read_only=True, default=None)
    service_name = serializers.CharField(source="service.name", read_only=True, default=None)
    country_code = serializers.CharField(source="country.code", read_only=True, default=None)
    provider_key = serializers.CharField(source="provider.adapter_key", read_only=True,
                                         default=None)

    class Meta:
        model = PricingRule
        fields = [
            "id", "name", "is_active", "service", "service_slug", "service_name", "country",
            "country_code", "provider", "provider_key", "markup_type", "markup_percent",
            "markup_fixed", "payment_fee_percent", "risk_buffer_percent", "rounding",
            "min_price", "max_price", "min_profit", "min_profit_below",
            "allow_below_cost", "priority", "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "service_slug", "service_name", "country_code",
                            "provider_key", "created_at", "updated_at"]

    def validate(self, attrs):
        minimum = attrs.get("min_price", getattr(self.instance, "min_price", None))
        maximum = attrs.get("max_price", getattr(self.instance, "max_price", None))
        if minimum is not None and maximum is not None and minimum > maximum:
            raise serializers.ValidationError(
                {"min_price": "The minimum price cannot exceed the maximum price."}
            )
        return attrs


class ExchangeRateSerializer(serializers.ModelSerializer):
    class Meta:
        model = ExchangeRate
        fields = ["id", "base_currency", "quote_currency", "rate", "source", "note",
                  "is_active", "fetched_at"]
        read_only_fields = ["id", "fetched_at", "source"]


class AuditLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditLog
        fields = ["id", "actor_email", "action", "target_type", "target_id", "ip_address",
                  "request_id", "metadata", "created_at"]
        read_only_fields = fields


class AdminActionSerializer(serializers.ModelSerializer):
    admin_email = serializers.CharField(source="admin.email", read_only=True)

    class Meta:
        model = AdminAction
        fields = ["id", "admin_email", "action", "target_type", "target_id", "reason",
                  "before", "after", "created_at"]
        read_only_fields = fields


class SuspiciousActivitySerializer(serializers.ModelSerializer):
    user_email = serializers.CharField(source="user.email", read_only=True, default="")
    linked_accounts = serializers.SerializerMethodField()

    class Meta:
        model = SuspiciousActivity
        fields = ["id", "user", "user_email", "kind", "level", "description", "evidence",
                  "linked_accounts", "resolved", "resolved_at", "resolution_note",
                  "created_at"]
        read_only_fields = [field for field in fields if field != "resolution_note"]

    def get_linked_accounts(self, obj) -> list[dict]:
        """For a shared-device signal: every account seen on that device.

        The "device" is a hash of browser and network, so accounts behind one
        mobile carrier address with the same phone model can be strangers -
        this list is what lets a reviewer tell a second account from a
        coincidence. Signals raised before the fingerprint was recorded fall
        back to the flagged user's most-shared device.
        """
        if obj.kind != SuspiciousActivity.Kind.SHARED_DEVICE:
            return []
        from django.db.models import Count

        from apps.accounts.models import UserDevice

        fingerprint = (obj.evidence or {}).get("fingerprint_hash", "")
        if not fingerprint and obj.user_id:
            mine = UserDevice.objects.filter(user_id=obj.user_id).values_list(
                "fingerprint_hash", flat=True)
            busiest = (UserDevice.objects.filter(fingerprint_hash__in=list(mine))
                       .values("fingerprint_hash")
                       .annotate(accounts=Count("user_id", distinct=True))
                       .order_by("-accounts").first())
            if busiest and busiest["accounts"] > 1:
                fingerprint = busiest["fingerprint_hash"]
        if not fingerprint:
            return []

        devices = (UserDevice.objects.filter(fingerprint_hash=fingerprint)
                   .select_related("user").order_by("user__created_at")[:20])
        return [
            {
                "id": str(device.user_id),
                "email": device.user.email,
                "date_joined": device.user.created_at,
                "is_email_verified": device.user.is_email_verified,
                "is_suspended": device.user.is_suspended,
                "first_seen_on_device": device.created_at,
                "last_seen_on_device": device.last_seen_at,
                "is_flagged_user": device.user_id == obj.user_id,
            }
            for device in devices
        ]


class ResolveFlagSerializer(serializers.Serializer):
    note = serializers.CharField(max_length=500, min_length=3)


class PriceChangeSerializer(serializers.ModelSerializer):
    changed_by_email = serializers.EmailField(source="changed_by.email", default=None,
                                              read_only=True)
    source_label = serializers.CharField(source="get_source_display", read_only=True)

    class Meta:
        from apps.pricing.models import PriceChange

        model = PriceChange
        fields = ["id", "service_name", "country_code", "provider_key", "old_price",
                  "new_price", "currency", "provider_cost", "provider_currency",
                  "exchange_rate", "pricing_rule_name", "source", "source_label",
                  "changed_by_email", "reason", "created_at"]
        read_only_fields = fields

from __future__ import annotations

from rest_framework import serializers

from apps.orders.models import Order, OrderEvent, OrderStatus, Refund


class OrderEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderEvent
        fields = ["id", "status", "label", "detail", "created_at"]
        read_only_fields = fields


class RefundSerializer(serializers.ModelSerializer):
    class Meta:
        model = Refund
        fields = ["reference", "amount", "currency", "reason", "status", "completed_at"]
        read_only_fields = fields


class OrderListSerializer(serializers.ModelSerializer):
    service_name = serializers.CharField(source="service.name", read_only=True)
    service_slug = serializers.CharField(source="service.slug", read_only=True)
    service_icon = serializers.CharField(source="service.icon_url", read_only=True)
    country_name = serializers.CharField(source="country.name", read_only=True)
    country_code = serializers.CharField(source="country.code", read_only=True)
    country_flag = serializers.CharField(source="country.flag_emoji", read_only=True)
    country_dial_code = serializers.CharField(source="country.dial_code", read_only=True)

    class Meta:
        model = Order
        fields = [
            "id",
            "reference",
            "service_name",
            "service_slug",
            "service_icon",
            "country_name",
            "country_code",
            "country_flag",
            "country_dial_code",
            "phone_number",
            "price",
            "currency",
            "status",
            "refund_status",
            "expires_at",
            "created_at",
        ]
        read_only_fields = fields


class OrderDetailSerializer(OrderListSerializer):
    """Full order view, including the timeline.

    The verification code is exposed **only** to the ordering user, and only
    when the provider agreement permits relaying it. Everywhere else it is an
    empty string - including in admin list views and in every log line.
    """

    events = OrderEventSerializer(many=True, read_only=True)
    refund = RefundSerializer(read_only=True)
    verification_code = serializers.SerializerMethodField()
    verification_message = serializers.SerializerMethodField()
    code_display_allowed = serializers.SerializerMethodField()
    seconds_remaining = serializers.SerializerMethodField()
    can_cancel = serializers.SerializerMethodField()
    can_complete = serializers.SerializerMethodField()
    can_report = serializers.SerializerMethodField()
    report_window_ends_at = serializers.SerializerMethodField()
    #: The provider reviews reports itself (TextVerified): a screenshot is
    #: required, and the window is the provider's few minutes, not ours.
    report_needs_evidence = serializers.SerializerMethodField()
    issue = serializers.SerializerMethodField()
    replacement_for = serializers.SerializerMethodField()
    can_reuse = serializers.SerializerMethodField()
    can_reactivate = serializers.SerializerMethodField()
    reactivate_price = serializers.SerializerMethodField()
    reuse_price = serializers.SerializerMethodField()
    reuse_of = serializers.SerializerMethodField()
    #: The state / area code and carrier the customer chose, e.g. "New Jersey 201, AT&T".
    number_choice = serializers.SerializerMethodField()

    class Meta(OrderListSerializer.Meta):
        # provider_cost, provider_currency and exchange_rate stay on the order
        # for staff, but are not sent to the customer: what we pay our supplier
        # is ours to know.
        fields = OrderListSerializer.Meta.fields + [
            "failure_reason",
            "verification_code",
            "verification_message",
            "code_display_allowed",
            "code_received_at",
            "completed_at",
            "seconds_remaining",
            "can_cancel",
            "can_complete",
            "events",
            "refund",
            "can_report",
            "report_window_ends_at",
            "report_needs_evidence",
            "issue",
            "replacement_for",
            "reusable_until",
            "can_reuse",
            "can_reactivate",
            "reactivate_price",
            "reuse_price",
            "reuse_of",
            "number_choice",
        ]
        read_only_fields = fields

    def get_can_reuse(self, obj: Order) -> bool:
        from apps.orders.services import reuse_blocker

        return self._is_owner(obj) and not reuse_blocker(obj)

    def get_reuse_price(self, obj: Order) -> str | None:
        """What reusing would cost now - the service's current price."""
        if not self.get_can_reuse(obj):
            return None
        return self._current_price(obj)

    def get_can_reactivate(self, obj: Order) -> bool:
        from apps.orders.services import reactivation_blocker

        if not self._is_owner(obj) or self.get_can_reuse(obj):
            return False
        return not reactivation_blocker(obj)

    def get_reactivate_price(self, obj: Order) -> str | None:
        """What reactivating costs: half what this order cost."""
        if not self.get_can_reactivate(obj):
            return None
        from apps.orders.services import reactivation_price

        return str(reactivation_price(obj))

    def _current_price(self, obj: Order) -> str | None:
        from apps.common.errors import APIError
        from apps.orders.services import candidate_offerings
        from apps.pricing.engine import quote_for_offering

        try:
            offering = next((o for o in candidate_offerings(obj.service.slug, obj.country.code)
                             if o.provider_id == obj.provider_id), None)
            return str(quote_for_offering(offering).customer_price) if offering else None
        except APIError:
            return None

    def get_reuse_of(self, obj: Order) -> str | None:
        return (obj.metadata or {}).get("reuse_of")

    def get_number_choice(self, obj: Order) -> str:
        return (obj.metadata or {}).get("number_choice", "")

    def get_can_report(self, obj: Order) -> bool:
        from apps.numbers.services import can_report

        return self._is_owner(obj) and can_report(obj)

    def get_report_window_ends_at(self, obj: Order):
        from apps.numbers.services import report_window_ends

        return report_window_ends(obj)

    def get_report_needs_evidence(self, obj: Order) -> bool:
        from apps.numbers.services import provider_reviews_reports

        return bool(obj.provider_id) and provider_reviews_reports(obj.provider.adapter_key)

    def get_issue(self, obj: Order) -> dict | None:
        from apps.numbers.serializers import CustomerIssueSerializer
        from apps.numbers.services import issue_for

        issue = issue_for(obj)
        return CustomerIssueSerializer(issue).data if issue else None

    def get_replacement_for(self, obj: Order) -> str | None:
        return (obj.metadata or {}).get("replacement_for")

    def _is_owner(self, obj: Order) -> bool:
        request = self.context.get("request")
        return bool(request and request.user.is_authenticated and obj.user_id == request.user.id)

    def get_code_display_allowed(self, obj: Order) -> bool:
        return obj.may_display_code

    def get_verification_code(self, obj: Order) -> str:
        if not self._is_owner(obj) or not obj.may_display_code:
            return ""
        return obj.verification_code

    def get_verification_message(self, obj: Order) -> str:
        if not self._is_owner(obj) or not obj.may_display_code:
            return ""
        return obj.verification_message

    def get_seconds_remaining(self, obj: Order) -> int:
        from django.utils import timezone

        if not obj.expires_at or obj.is_terminal:
            return 0
        return max(0, int((obj.expires_at - timezone.now()).total_seconds()))

    def get_can_cancel(self, obj: Order) -> bool:
        return obj.status in {
            OrderStatus.PROCESSING,
            OrderStatus.NUMBER_ASSIGNED,
            OrderStatus.WAITING_FOR_CODE,
        }

    def get_can_complete(self, obj: Order) -> bool:
        return obj.status == OrderStatus.CODE_RECEIVED


class CreateOrderSerializer(serializers.Serializer):
    """Note what is *not* here: price.

    The client tells us what it wants, never what it costs. The server prices
    the order from the catalog every single time.
    """

    service = serializers.SlugField(max_length=64)
    country = serializers.CharField(max_length=2)
    idempotency_key = serializers.CharField(max_length=128, required=False, allow_blank=True)
    #: Optional, comma-separated: "201,203" and "att,tmo". Empty means any.
    area_codes = serializers.CharField(max_length=250, required=False, allow_blank=True)
    carriers = serializers.CharField(max_length=40, required=False, allow_blank=True)

    def validate_country(self, value: str) -> str:
        return value.upper()


class QuoteSerializer(serializers.Serializer):
    service = serializers.SlugField(max_length=64)
    country = serializers.CharField(max_length=2)
    area_codes = serializers.CharField(max_length=250, required=False, allow_blank=True)
    carriers = serializers.CharField(max_length=40, required=False, allow_blank=True)

    def validate_country(self, value: str) -> str:
        return value.upper()

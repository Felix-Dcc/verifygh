"""Payment provider registry.

Adding Hubtel, Flutterwave or a direct MNO integration means writing one adapter
and registering it here. Nothing in `apps/wallet`, `apps/orders` or the API layer
changes.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.db import transaction

from apps.common.errors import ServiceUnavailable, ValidationFailed
from apps.payments.base import PaymentProvider
from apps.payments.hubtel import HubtelProvider
from apps.payments.implemented import IMPLEMENTED_PAYMENT_PROVIDERS
from apps.payments.manual import ManualDepositProvider
from apps.payments.megapay import MegaPayProvider
from apps.payments.mock import MockPaymentProvider
from apps.payments.mojopay import MojoPayProvider
from apps.payments.moolre import MoolreProvider
from apps.payments.paystack import PaystackProvider
from apps.payments.sendi import SendiProvider

logger = logging.getLogger("verifygh.payments")

_REGISTRY: dict[str, type[PaymentProvider]] = {
    MockPaymentProvider.key: MockPaymentProvider,
    PaystackProvider.key: PaystackProvider,
    MoolreProvider.key: MoolreProvider,
    SendiProvider.key: SendiProvider,
    MojoPayProvider.key: MojoPayProvider,
    # Never selected as PAYMENT_PROVIDER: it answers the sweeps for manual
    # top-ups, which staff settle by hand.
    ManualDepositProvider.key: ManualDepositProvider,
    HubtelProvider.key: HubtelProvider,
    MegaPayProvider.key: MegaPayProvider,
}


def register(adapter: type[PaymentProvider]) -> type[PaymentProvider]:
    _REGISTRY[adapter.key] = adapter
    return adapter


def available_adapters() -> list[str]:
    return sorted(_REGISTRY)


def ready_gateways() -> set[str]:
    """Gateways staff may switch to: their live keys passed the boot checks."""
    return {settings.VERIFYGH["PAYMENT_PROVIDER"], *settings.PAYMENT_GATEWAYS_READY}


def active_gateway() -> str:
    """The gateway new top-ups use: the one staff chose, else PAYMENT_PROVIDER."""
    from apps.common.models import MaintenanceState

    chosen = MaintenanceState.objects.filter(pk=1).values_list(
        "payment_provider", flat=True).first()
    if chosen and chosen not in ready_gateways():
        # Its keys were removed from the server after it was chosen.
        logger.error("chosen_gateway_not_ready", extra={"adapter_key": chosen})
        chosen = ""
    return chosen or settings.VERIFYGH["PAYMENT_PROVIDER"]


def gateway_choices() -> dict:
    active, ready = active_gateway(), ready_gateways()
    return {
        "active": active,
        "gateways": [
            {"key": key, "name": _REGISTRY[key].display_name, "ready": key in ready}
            for key in sorted((IMPLEMENTED_PAYMENT_PROVIDERS - {"mock"}) | {active})
            if key in _REGISTRY
        ],
    }


def choose_gateway(*, key, actor, request=None) -> dict:
    """Send new top-ups through another gateway. Open payments stay on theirs."""
    from apps.audit.services import record_admin_action
    from apps.common.models import MaintenanceState

    if not isinstance(key, str) or key not in _REGISTRY:
        raise ValidationFailed("Choose one of the listed gateways.")
    if key not in ready_gateways():
        raise ValidationFailed(
            f"{_REGISTRY[key].display_name} has no live keys on the server yet.")
    with transaction.atomic():
        MaintenanceState.objects.get_or_create(pk=1)
        state = MaintenanceState.objects.select_for_update().get(pk=1)
        before = active_gateway()
        state.payment_provider = key
        state.updated_by = actor
        state.save(update_fields=["payment_provider", "updated_by", "updated_at"])
        record_admin_action(admin=actor, action="PAYMENT_GATEWAY_CHANGED", target=state,
                            reason="Switched from the admin",
                            before={"payment_provider": before},
                            after={"payment_provider": key}, request=request)
    logger.warning("payment_gateway_changed", extra={"adapter_key": key})
    return gateway_choices()


def get_payment_provider(key: str | None = None) -> PaymentProvider:
    provider_key = key or active_gateway()
    adapter = _REGISTRY.get(provider_key)
    if adapter is None:
        logger.error("unknown_payment_adapter", extra={"adapter_key": provider_key})
        raise ServiceUnavailable(
            "Payments are temporarily unavailable.", code="UNKNOWN_PAYMENT_PROVIDER"
        )
    return adapter()


def webhook_providers() -> set[str]:
    """Providers allowed to deliver callbacks.

    Every registered adapter is importable, but only gateways with live keys
    (plus any explicitly listed for a switchover) may have their webhook
    endpoint reached: staff can switch gateway at any moment, and payments
    already open on the old one must still be confirmed. Leaving the mock
    adapter's endpoint live in production would let anyone who knows its default
    secret confirm payments that never happened.
    """
    enabled = ready_gateways()
    enabled.update(key for key in settings.VERIFYGH.get("WEBHOOK_PROVIDERS", []) if key)
    return {key for key in enabled if key in _REGISTRY}

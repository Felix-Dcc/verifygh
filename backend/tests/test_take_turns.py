# ruff: noqa: F811 - pytest fixtures imported from test_provider_funding
"""Two providers working together (owner's choice, 9 Dec 2026).

WhatsApp, Facebook and Telegram orders are shared out in turn; a customer whose
number got no code is moved to the other provider; a staff-approved replacement
comes from the other provider too. The customer never pays more than was shown.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from apps.orders.models import Order, OrderStatus
from apps.verification import mock as verification_mock
from tests.test_provider_funding import (  # noqa: F401 - fixtures
    _commit_hooks,
    buy,
    buyer,
    instagram_us,
    mock_provider,
    second_provider,
    set_balance,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def both(mock_provider, second_provider):
    verification_mock.force_scenario("HAPPY")
    set_balance("100", mock_provider)
    set_balance("100", second_provider, key="mock2")
    return mock_provider, second_provider


def _providers(user, service, n):
    keys = []
    for _ in range(n):
        response = buy(user, service=service)
        assert response.status_code == 201, response.data
        order = Order.objects.get(reference=response.data["reference"])
        keys.append(order.provider.adapter_key)
        # Finished, so the next purchase is not held back by the active-order cap.
        Order.objects.filter(pk=order.pk).update(status=OrderStatus.COMPLETED)
    return keys


def test_whatsapp_orders_take_turns(api, auth, buyer, both):
    assert _providers(auth(buyer), "whatsapp", 4) == ["mock", "mock2", "mock", "mock2"]


def test_other_services_stay_with_the_first_provider(api, auth, buyer, both):
    assert _providers(auth(buyer), "instagram", 2) == ["mock", "mock"]


def test_no_code_sends_the_next_number_to_the_other_provider(api, auth, buyer, both):
    client = auth(buyer)
    first = buy(client, service="telegram")
    order = Order.objects.get(reference=first.data["reference"])
    assert order.provider.adapter_key == "mock"
    Order.objects.filter(pk=order.pk).update(status=OrderStatus.REFUNDED)
    # mock2 has had more telegram orders today, so taking turns alone would
    # pick mock: only the no-code rule sends this customer to mock2.
    for n in range(2):
        clone = Order.objects.get(pk=order.pk)
        clone.pk, clone.provider = None, both[1]
        clone.reference, clone.idempotency_key = f"VGH-CLONE{n}", f"clone-{n}"
        clone.provider_order_id = f"clone-{n}"
        clone.status = OrderStatus.COMPLETED
        clone.save()
    Order.objects.filter(reference__startswith="VGH-CLONE").update(
        created_at=order.created_at - timedelta(hours=3))  # older than the no-code window

    second = buy(client, service="telegram")
    assert Order.objects.get(reference=second.data["reference"]).provider.adapter_key == "mock2"

"""Switching the gateway for new top-ups from Admin > Payments (26 Dec 2026)."""

from __future__ import annotations

import pytest

from apps.audit.models import AdminAction
from apps.payments.registry import active_gateway, get_payment_provider, webhook_providers

pytestmark = pytest.mark.django_db

URL = "/api/v1/admin/payment-gateway/"


@pytest.fixture(autouse=True)
def gateways(settings):
    settings.VERIFYGH = {**settings.VERIFYGH, "PAYMENT_PROVIDER": "mojopay",
                         "WEBHOOK_PROVIDERS": []}
    settings.PAYMENT_GATEWAYS_READY = ["mojopay", "sendi"]


@pytest.fixture
def staff(admin_user, auth):
    return auth(admin_user, "Correct-Horse-Battery-3")


def switch(client, key):
    return client.post(URL, {"gateway": key}, format="json")


def test_staff_switch_gateway_and_it_is_recorded(staff, api):
    listed = staff.get(URL).data
    assert listed["active"] == "mojopay"
    ready = {row["key"]: row["ready"] for row in listed["gateways"]}
    assert ready["sendi"] and ready["mojopay"] and not ready["megapay"]
    assert "mock" not in ready and "manual" not in ready

    response = switch(staff, "sendi")
    assert response.status_code == 200 and response.data["active"] == "sendi"
    assert get_payment_provider().key == "sendi"
    # A payment already open on another gateway still goes back to that one,
    # and that gateway's callbacks are still accepted.
    assert get_payment_provider("mojopay").key == "mojopay"
    assert webhook_providers() == {"mojopay", "sendi"}
    # The deposit page follows.
    assert api.get("/api/v1/payments/options/").data["hosted_checkout"] is True

    entry = AdminAction.objects.get(action="PAYMENT_GATEWAY_CHANGED")
    assert entry.before == {"payment_provider": "mojopay"}
    assert entry.after == {"payment_provider": "sendi"}


@pytest.mark.parametrize("key", ["megapay", "mock", "manual", "nope", "", None, ["sendi"]])
def test_a_gateway_without_live_keys_is_refused(staff, key):
    assert switch(staff, key).status_code == 400
    assert active_gateway() == "mojopay"


def test_removing_the_keys_falls_back_to_the_server_setting(staff, settings):
    switch(staff, "sendi")
    settings.PAYMENT_GATEWAYS_READY = ["mojopay"]
    assert active_gateway() == "mojopay"


def test_customers_cannot_see_or_switch(user, auth):
    client = auth(user)
    assert client.get(URL).status_code == 403
    assert switch(client, "sendi").status_code == 403
    assert active_gateway() == "mojopay"


def test_support_can_see_but_not_switch(support_user, auth):
    client = auth(support_user, "Correct-Horse-Battery-4")
    assert client.get(URL).status_code == 200
    assert switch(client, "sendi").status_code == 403
    assert active_gateway() == "mojopay"

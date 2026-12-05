"""Choosing an area code and/or carrier on a TextVerified number.

TextVerified prices these per service (its pricing call takes `areaCode` and
`carrier` flags), and takes the choice as `areaCodeSelectOption` /
`carrierSelectOption` when the number is created.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from apps.orders.models import Order, OrderStatus
from apps.pricing.engine import quote_for_offering
from apps.catalog.models import ProviderService
from apps.wallet.services import get_or_create_wallet
from tests.test_textverified_primary import (  # noqa: F401 - fixtures
    ORDERS, Reply, authorise, buyer, creates, tv, tv_catalog, verification_routes,
)

pytestmark = pytest.mark.django_db

QUOTE = f"{ORDERS}quote/"
OPTIONS = f"{ORDERS}number-options/"


@pytest.fixture
def tv_options(tv):
    """Their documented price rule here: the area code dearer than the carrier."""
    base = {"tiktok": 0.50, "whatsapp": 1.25}

    def price(body, params):
        cost = base[body["serviceName"]]
        cost += 0.30 if body["areaCode"] else 0
        cost += 0.10 if body["carrier"] else 0
        return Reply(200, {"serviceName": body["serviceName"], "price": round(cost, 2)})

    tv["routes"][("POST", "/api/pub/v2/pricing/verifications")] = price
    tv["routes"][("GET", "/api/pub/v2/area-codes")] = Reply(200, [
        {"areaCode": "212", "state": "New York"}, {"areaCode": "201", "state": "New Jersey"}])
    return tv


def test_the_buy_screen_is_offered_area_codes_and_carriers(tv_options, tv_catalog, buyer, auth):
    authorise(tv_catalog)
    data = auth(buyer).get(OPTIONS, {"service": "tiktok", "country": "US"}).data

    assert data["available"] is True
    assert data["area_codes"] == [{"code": "201", "state": "New Jersey"},
                                  {"code": "212", "state": "New York"}]
    assert {c["code"]: c["name"] for c in data["carriers"]} == {
        "att": "AT&T", "tmo": "T-Mobile", "vz": "Verizon"}


def test_options_are_priced_from_the_providers_own_price(tv_options, tv_catalog, buyer, auth):
    authorise(tv_catalog)
    client = auth(buyer)
    plain = client.get(QUOTE, {"service": "tiktok", "country": "US"}).data
    area = client.get(QUOTE, {"service": "tiktok", "country": "US", "area_codes": "201"}).data
    both = client.get(QUOTE, {"service": "tiktok", "country": "US",
                              "area_codes": "201", "carriers": "att"}).data

    assert Decimal(plain["price"]) < Decimal(area["price"]) < Decimal(both["price"])
    assert area["price_without_options"] == plain["price"]
    # Same pricing rule as a plain number, applied to the provider's $0.90.
    offering = ProviderService.objects.get(provider=tv_catalog, provider_service_code="tiktok")
    offering.cost_amount = Decimal("0.90")
    offering.customer_price = None
    assert Decimal(both["price"]) == quote_for_offering(offering, override=None).customer_price


def test_a_purchase_sends_the_choice_and_charges_the_option_price(
        tv_options, tv_catalog, buyer, auth, django_capture_on_commit_callbacks):
    authorise(tv_catalog)
    verification_routes(tv_options)
    client = auth(buyer)
    quoted = client.get(QUOTE, {"service": "tiktok", "country": "US",
                                "area_codes": "212,201", "carriers": "vz"}).data

    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(ORDERS, {"service": "tiktok", "country": "US",
                                        "area_codes": "212,201", "carriers": "vz"}, format="json")
    assert response.status_code == 201, response.data
    order = Order.objects.get(reference=response.data["reference"])

    assert order.price == Decimal(quoted["price"])
    # Priced from the option cost (the order then records what was actually billed).
    assert Decimal(order.price_breakdown["provider_cost"]) == Decimal("0.9000")
    assert order.metadata["number_options"] == {"area_codes": ["201", "212"], "carriers": ["vz"]}
    sent = creates(tv_options)[0]["json"]
    assert sent["areaCodeSelectOption"] == ["201", "212"]
    assert sent["carrierSelectOption"] == ["vz"]
    assert sent["maxPrice"] == pytest.approx(0.95)  # $0.90 + 5%, rounded up
    assert "New Jersey 201; New York 212, Verizon" in order.events.first().detail
    assert response.data["number_choice"] == "New Jersey 201; New York 212, Verizon"
    assert get_or_create_wallet(buyer).balance == Decimal("200.00") - order.price


def test_a_plain_purchase_sends_no_options(tv_options, tv_catalog, buyer, auth,
                                           django_capture_on_commit_callbacks):
    authorise(tv_catalog)
    verification_routes(tv_options)
    with django_capture_on_commit_callbacks(execute=True):
        auth(buyer).post(ORDERS, {"service": "tiktok", "country": "US"}, format="json")
    sent = creates(tv_options)[0]["json"]
    assert "areaCodeSelectOption" not in sent and "carrierSelectOption" not in sent


@pytest.mark.parametrize("field,value", [
    ("area_codes", "999"),      # not in their list
    ("area_codes", "20"),       # not three digits
    ("carriers", "sprint"),     # not a carrier they offer
    ("area_codes", ",".join(str(200 + n) for n in range(51))),  # too many
])
def test_bad_choices_are_refused_before_any_charge(tv_options, tv_catalog, buyer, auth, field,
                                                  value, django_capture_on_commit_callbacks):
    authorise(tv_catalog)
    with django_capture_on_commit_callbacks(execute=True):
        response = auth(buyer).post(ORDERS, {"service": "tiktok", "country": "US",
                                             field: value}, format="json")
    assert response.status_code == 400
    assert not Order.objects.filter(user=buyer).exists()
    assert creates(tv_options) == []


def test_no_number_with_that_area_code_refunds_without_marking_out_of_stock(
        tv_options, tv_catalog, buyer, auth, django_capture_on_commit_callbacks, monkeypatch):
    from apps.catalog import stock
    from apps.verification import textverified

    monkeypatch.setattr(textverified, "UNAVAILABLE_RETRY_SECONDS", 0)
    refused = []
    monkeypatch.setattr(stock, "note_refused", lambda offering: refused.append(offering))
    authorise(tv_catalog)
    tv_options["routes"][("POST", "/api/pub/v2/verifications")] = Reply(
        400, {"errorCode": "Unavailable", "errorDescription": "No inventory."})

    with django_capture_on_commit_callbacks(execute=True):
        response = auth(buyer).post(ORDERS, {"service": "tiktok", "country": "US",
                                             "area_codes": "201"}, format="json")
    order = Order.objects.get(reference=response.data["reference"])

    assert order.status == OrderStatus.REFUNDED
    assert "area code or carrier" in order.failure_reason
    assert refused == []
    assert get_or_create_wallet(buyer).balance == Decimal("200.00")


def test_states_and_carriers_are_only_for_us_numbers(tv_options, tv_catalog, buyer, auth):
    from apps.catalog.models import Country
    from apps.common.errors import ValidationFailed
    from apps.orders.services import check_number_options

    authorise(tv_catalog)
    data = auth(buyer).get(OPTIONS, {"service": "tiktok", "country": "GB"}).data
    assert data == {"available": False, "area_codes": [], "carriers": []}

    offering = ProviderService.objects.get(provider=tv_catalog, provider_service_code="tiktok")
    offering.country = Country(code="GB", name="United Kingdom")
    with pytest.raises(ValidationFailed):
        check_number_options(offering, {"area_codes": ["201"], "carriers": []})

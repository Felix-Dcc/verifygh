"""5SIM adapter, against a fake that answers like the samples in 5SIM's API
reference (5sim.net/docs)."""

from __future__ import annotations

from datetime import UTC, timedelta
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.catalog.models import Service
from apps.common.errors import ProviderError
from apps.verification.base import ProviderOrderState
from apps.verification.fivesim import FiveSimProvider, best_operator
from apps.verification.registry import available_adapters

pytestmark = pytest.mark.django_db

KEY = "ci-fivesim-key-not-real"
SOON = (timezone.now() + timedelta(minutes=15)).isoformat()


class _Response:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = payload if isinstance(payload, str) else ""

    def json(self):
        if isinstance(self._payload, str):
            raise ValueError("not json")
        return self._payload


def _order(status="PENDING", sms=None, expires=SOON):
    return {"id": 11631253, "phone": "+233501234567", "operator": "virtual34",
            "product": "telegram", "price": 0.35, "status": status, "expires": expires,
            "sms": sms, "created_at": "2026-12-05T08:13:38Z", "country": "ghana"}


class Fake5Sim:
    def __init__(self):
        self.calls: list[dict] = []
        self.buy = _Response(_order())
        self.check = _order()
        self.reuse = _Response({**_order(), "id": 11631299})

    def __call__(self, method, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": dict(headers or {})})
        path = url.split("5sim.net", 1)[1]
        if path == "/v1/guest/countries":
            return _Response({"ghana": {"iso": {"gh": 1}, "prefix": {"+233": 1},
                                        "text_en": "Ghana"},
                              "usa": {"iso": {"us": 1}, "prefix": {"+1": 1}, "text_en": "USA"}})
        if path == "/v1/guest/prices" and "product" in (params or {}):
            # The same list, turned round: product -> country -> operators.
            ghana = self._country_prices()["ghana"]
            return _Response({params["product"]: {"ghana": ghana.get(params["product"], {})}})
        if path == "/v1/guest/prices":
            return _Response(self._country_prices())
        if path.startswith("/v1/user/buy/activation/"):
            return self.buy
        if path.startswith("/v1/user/check/"):
            return _Response(self.check)
        if path.startswith("/v1/user/reuse/"):
            return self.reuse
        if path.startswith("/v1/user/ban/"):
            return _Response(_order(status="BANNED"))
        if path.startswith("/v1/user/cancel/"):
            return _Response(_order(status="CANCELED"))
        if path == "/v1/user/profile":
            return _Response({"id": 1, "balance": 12.5, "frozen_balance": 0.35, "rating": 96})
        raise AssertionError(path)

    @staticmethod
    def _country_prices():
        return {"ghana": {
                "telegram": {
                    "virtual34": {"cost": 0.35, "count": 120, "rate": 80},
                    "virtual21": {"cost": 0.20, "count": 50, "rate": 12},   # cheaper, rarely works
                    "virtual2": {"cost": 0.30, "count": 0, "rate": 99},     # best, but empty
                },
                "vercel": {"virtual34": {"cost": 0.04, "count": 9}},        # not in our shop
                "twitter": {"virtual4": {"cost": 0.08, "count": 7}},        # our "x"
            }}


@pytest.fixture
def five(settings, monkeypatch):
    cache.clear()
    settings.PROVIDER_CREDENTIALS = {**settings.PROVIDER_CREDENTIALS,
                                     "fivesim": {"api_key": KEY, "base_url": ""}}
    settings.VERIFYGH = {**settings.VERIFYGH, "MARKETPLACE_COUNTRIES": ["GH"]}
    fake = Fake5Sim()
    monkeypatch.setattr("apps.verification.fivesim.requests.Session.request", fake)
    monkeypatch.setattr("apps.verification.pacing.wait_turn", lambda *a, **k: True)
    yield fake
    cache.clear()


def test_it_is_registered():
    assert "fivesim" in available_adapters()


def test_the_operator_most_likely_to_deliver_wins_among_those_in_stock():
    assert best_operator({"a": {"cost": 1, "count": 5, "rate": 40},
                          "b": {"cost": 2, "count": 5, "rate": 90},
                          "c": {"cost": 0.1, "count": 0, "rate": 99}}) == ("b", Decimal("2"), 5)
    assert best_operator({"a": {"cost": 1, "count": 5}, "b": {"cost": 0.5, "count": 5}}) \
        == ("b", Decimal("0.5"), 5)       # no rates: the cheaper
    assert best_operator({"a": {"cost": 1, "count": 0}}) is None


def test_an_operator_that_rarely_delivers_is_never_sold():
    """UK WhatsApp on 6 Dec 2026: the only measured operator got codes 2.26% of
    the time, the rest unmeasured. Sold out beats a near-certain refund."""
    assert best_operator({"virtual34": {"cost": 0.935, "count": 2948684, "rate": 2.26},
                          "virtual66": {"cost": 0.93, "count": 241, "rate": 0}}) is None
    assert best_operator({"a": {"cost": 0.8, "count": 9, "rate": 11.11},
                          "b": {"cost": 1.4, "count": 9, "rate": 20}}) == ("b", Decimal("1.4"), 9)


def test_the_catalogue_lists_only_services_in_our_shop_at_the_chosen_operators_price(five):
    Service.objects.create(slug="telegram", name="Telegram")
    Service.objects.create(slug="x", name="X (Twitter)")
    offerings = FiveSimProvider().get_services()
    assert sorted((o.code, o.country_code, o.cost, o.available_count) for o in offerings) == [
        ("telegram", "GH", Decimal("0.35"), 120), ("x", "GH", Decimal("0.08"), 7)]
    FiveSimProvider().create_order("x", "GH", "idem-x")
    assert five.calls[-1]["url"].endswith("/buy/activation/ghana/virtual4/twitter")


def test_an_order_buys_from_that_operator_with_the_key_in_a_header_only(five):
    order = FiveSimProvider().create_order("telegram", "GH", "idem-1")
    buy = [c for c in five.calls if "/buy/activation/" in c["url"]][0]
    assert buy["url"].endswith("/v1/user/buy/activation/ghana/virtual34/telegram")
    assert buy["headers"]["Authorization"] == f"Bearer {KEY}"
    assert all(KEY not in c["url"] and KEY not in str(c["params"]) for c in five.calls)
    assert "Authorization" not in [c for c in five.calls if "/guest/" in c["url"]][0]["headers"]
    assert order.provider_order_id == "11631253"
    assert order.phone_number == "+233501234567"
    assert order.cost == Decimal("0.35")
    assert order.state == ProviderOrderState.WAITING_FOR_CODE


@pytest.mark.parametrize("reply,code,operational", [
    (_Response("no free phones"), "Unavailable", False),
    (_Response("not enough user balance", 400), "not enough user balance", True),
    (_Response("bad operator", 400), "bad operator", False),
])
def test_a_refused_purchase_raises(five, reply, code, operational):
    five.buy = reply
    with pytest.raises(ProviderError) as caught:
        FiveSimProvider().create_order("telegram", "GH", "idem-1")
    assert caught.value.provider_code == code
    assert caught.value.operational is operational


def test_a_code_is_proven_by_the_message(five):
    five.check = _order(status="RECEIVED", sms=[{
        "created_at": "2026-12-05T08:20:38Z", "date": "2026-12-05T08:19:38Z",
        "sender": "Telegram", "text": "Telegram code: 09363", "code": "09363"}])
    status = FiveSimProvider().get_order_status("11631253")
    assert status.state == ProviderOrderState.CODE_RECEIVED
    assert status.code.code == "09363"
    assert status.code.full_text == "Telegram code: 09363"


@pytest.mark.parametrize("order,state", [
    (_order("PENDING"), ProviderOrderState.WAITING_FOR_CODE),
    (_order("RECEIVED", sms=[]), ProviderOrderState.WAITING_FOR_CODE),
    (_order("FINISHED", sms=[]), ProviderOrderState.EXPIRED),
    (_order("TIMEOUT"), ProviderOrderState.EXPIRED),
    (_order("CANCELED"), ProviderOrderState.CANCELLED),
    (_order("BANNED"), ProviderOrderState.CANCELLED),
    (_order("PENDING", expires=(timezone.now() - timedelta(seconds=5)).isoformat()),
     ProviderOrderState.EXPIRED),
    (_order("SOMETHINGNEW"), ProviderOrderState.WAITING_FOR_CODE),
])
def test_statuses_without_a_message_never_read_as_delivered(five, order, state):
    five.check = order
    assert FiveSimProvider().get_order_status("11631253").state == state


def test_stock_for_every_country_is_one_call_per_service(five):
    provider = FiveSimProvider()
    for _ in range(3):
        provider.get_availability("telegram", "GH")
    assert len([c for c in five.calls if c["params"] == {"product": "telegram"}]) == 1


def test_cancel_stock_and_balance(five):
    provider = FiveSimProvider()
    assert provider.cancel_order("11631253") is True
    assert provider.get_availability("telegram", "GH").count == 120
    assert provider.get_availability("telegram", "ZZ").available is False
    assert provider.get_balance().available == Decimal("12.5")
    assert provider.health_check() is True


def test_without_a_key_nothing_is_bought(settings):
    settings.PROVIDER_CREDENTIALS = {**settings.PROVIDER_CREDENTIALS, "fivesim": {}}
    provider = FiveSimProvider()
    assert provider.is_configured is False
    assert provider.health_check() is False


def test_a_code_opens_the_reuse_window_and_reuse_asks_for_the_same_number(five):
    five.check = _order(status="RECEIVED", sms=[{
        "date": "2026-12-05T08:19:38Z", "text": "code 1", "code": "1"}])
    status = FiveSimProvider().get_order_status("11631253")
    assert status.reusable_until is not None

    again = FiveSimProvider().reuse_order("11631253", "idem-r")
    assert five.calls[-1]["url"].endswith("/v1/user/reuse/telegram/233501234567")
    assert again.provider_order_id == "11631299"
    assert FiveSimProvider().get_order_status("11631253").reusable_until  # unchanged


def test_a_refused_reuse_raises_so_the_customer_is_refunded(five):
    five.reuse = _Response("reuse expired", 400)
    with pytest.raises(ProviderError):
        FiveSimProvider().reuse_order("11631253", "idem-r")


def test_a_report_bans_the_number_at_5sim(five):
    provider = FiveSimProvider()
    assert provider.supports_issue_reports and provider.reports_straight_away
    assert provider.report_number_issue("11631253", "NUMBER_ALREADY_LINKED") is True
    assert five.calls[-1]["url"].endswith("/v1/user/ban/11631253")


def test_every_country_is_synced_whatever_the_shop_sells(five, settings):
    settings.VERIFYGH = {**settings.VERIFYGH, "MARKETPLACE_COUNTRIES": ["US"]}
    assert {c.code for c in FiveSimProvider().get_countries()} == {"GH", "US"}


def test_a_sold_out_service_is_listed_as_sold_out_not_left_as_it_was(five, monkeypatch):
    Service.objects.create(slug="telegram", name="Telegram")
    Service.objects.create(slug="claude", name="Claude")
    monkeypatch.setattr(Fake5Sim, "_country_prices", staticmethod(lambda: {"ghana": {
        "telegram": {"virtual34": {"cost": 0.35, "count": 0}},
        "claudeai": {"virtual4": {"cost": 0.5, "count": 3}}}}))
    offerings = {o.code: o for o in FiveSimProvider().get_services()}
    assert offerings["telegram"].available is False
    assert offerings["telegram"].cost == Decimal("0.35")
    assert offerings["claude"].available is True       # 5SIM's "claudeai"
    # A 5SIM number waits 20 minutes for its code (observed on a real order),
    # in stock or not, so the buy screen states the same as 5SIM.
    assert {o.ttl_minutes for o in offerings.values()} == {20}


def test_a_second_sync_writes_only_what_changed(five, django_assert_max_num_queries):
    from apps.catalog.models import ProviderService
    from apps.catalog.services import sync_catalog

    Service.objects.create(slug="telegram", name="Telegram")
    Service.objects.create(slug="x", name="X (Twitter)")
    first = sync_catalog("fivesim")
    assert first["offerings"] == 2 and not first["errors"]
    cache.clear()
    with django_assert_max_num_queries(30):
        second = sync_catalog("fivesim")
    assert second["offerings"] == 2 and not second.get("cost_changes")
    assert ProviderService.objects.filter(provider__adapter_key="fivesim").count() == 2


def test_a_second_provider_never_renames_a_country(five):
    from apps.catalog.models import Country
    from apps.catalog.services import sync_catalog

    Country.objects.create(code="US", name="United States")
    sync_catalog("fivesim")
    assert Country.objects.get(code="US").name == "United States"   # not 5SIM's "USA"
    assert Country.objects.get(code="GH").name == "Ghana"            # new: 5SIM's name


def test_stock_for_150_countries_does_not_spend_the_call_budget(five, settings):
    from apps.verification.registry import get_provider

    settings.VERIFYGH = {**settings.VERIFYGH, "PROVIDER_RATE_LIMIT_PER_MINUTE": 2}
    provider = get_provider("fivesim")
    for _ in range(10):
        assert provider.get_availability("telegram", "GH").available is True


def test_the_shop_warmer_never_runs_twice_at_once():
    from apps.catalog.tasks import warm_marketplace

    cache.set("warm-marketplace:running", 1, 60)
    try:
        assert warm_marketplace() == 0
    finally:
        cache.delete("warm-marketplace:running")


def test_a_throttled_country_is_asked_again_after_the_pause(five, monkeypatch):
    from apps.verification import pacing

    Service.objects.create(slug="telegram", name="Telegram")
    real = five.__call__
    refused = {"left": 1}

    def once_429(method, url, params=None, headers=None, timeout=None):
        if params == {"country": "ghana"} and refused["left"]:
            refused["left"] -= 1
            return _Response({}, status_code=429)
        return real(method, url, params=params, headers=headers, timeout=timeout)

    monkeypatch.setattr("apps.verification.fivesim.requests.Session.request",
                        staticmethod(once_429))
    offerings = FiveSimProvider().get_services()
    assert [o.code for o in offerings] == ["telegram"]
    assert pacing.throttled("fivesim")   # customers' calls are not delayed; the sync was


def test_a_bought_number_expires_exactly_when_5sim_says(five):
    """Our countdown and expiry sweep follow 5SIM's own `expires`, to the second."""
    from datetime import datetime

    dto = FiveSimProvider()._order(_order(expires="2026-12-06T16:17:33.838603028Z"))

    assert dto.expires_at == datetime(2026, 12, 6, 16, 17, 33, 838603, tzinfo=UTC)


def test_a_sync_that_changes_every_row_saves_them_in_batches(
        five, django_assert_max_num_queries):
    """On 6 Dec 2026 a change to all 17,600 rows (15 -> 20 minutes) saved one
    row at a time and ran out of time; the query count must not grow per row."""
    from apps.catalog.models import ProviderService
    from apps.catalog.services import sync_catalog

    Service.objects.create(slug="telegram", name="Telegram")
    Service.objects.create(slug="x", name="X (Twitter)")
    sync_catalog("fivesim")
    rows = ProviderService.objects.filter(provider__adapter_key="fivesim")
    rows.update(ttl_minutes=15)
    cache.clear()

    with django_assert_max_num_queries(30):
        sync_catalog("fivesim")

    assert set(rows.values_list("ttl_minutes", flat=True)) == {20}

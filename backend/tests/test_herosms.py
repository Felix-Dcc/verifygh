"""HeroSMS adapter, against a fake that answers in the SMS-Activate protocol."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
import requests
from django.core.cache import cache

from apps.catalog.models import Country, Service
from apps.common.errors import ProviderError, ServiceUnavailable
from apps.verification.base import ProviderOrderState
from apps.verification.herosms import HeroSmsProvider
from apps.verification.registry import available_adapters

pytestmark = pytest.mark.django_db

KEY = "ci-herosms-key-not-real"
#: activationEndTime is Moscow time (UTC+3); always 15 minutes ahead.
LATER = (datetime.now(UTC) + timedelta(hours=3, minutes=15)).strftime("%Y-%m-%d %H:%M:%S")


class _Response:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.text = payload if isinstance(payload, str) else ""

    def json(self):
        if isinstance(self._payload, str):
            raise ValueError("not json")
        return self._payload


class FakeHero:
    def __init__(self):
        self.calls: list[dict] = []
        self.number = {"activationId": "635468024", "phoneNumber": "233501234567",
                       "activationCost": "0.45", "activationEndTime": LATER,
                       "activationOperator": "mtn"}
        self.status = "STATUS_WAIT_CODE"
        self.prices = {"38": {"tg": {"cost": 0.45, "count": 120},
                              "wa": {"cost": 1.2, "count": 0},
                              "zz": {"cost": 0.1, "count": 9},     # not in our shop yet
                              "full": {"cost": 9.0, "count": 9},   # a rental: never
                              "pf": {"cost": 0.2, "count": 9}}}    # our Plenty Of Fish
        self.tiers: dict = {}

    def __call__(self, method, url, params=None, timeout=None, headers=None):
        self.calls.append(dict(params or {}))
        if url.endswith("/api/v1/activations/offers/sms"):
            assert headers == {"Authorization": f"ApiKey {KEY}"}
            wanted = params.get("services")
            data: dict = {}
            for country, services in self.prices.items():
                for code, entry in services.items():
                    if wanted in (None, code):
                        data.setdefault(code, {})[country] = self.tiers.get(
                            (code, country),
                            {"prices": {"default": entry["cost"]},
                             "counts": {"total": entry["count"]},
                             "map": {str(entry["cost"]): entry["count"]}})
            return _Response({"data": data})
        action = params["action"]
        if action == "getCountries":
            return _Response({"38": {"id": 38, "eng": "Ghana", "visible": 1},
                              "12": {"id": 12, "eng": "USA (virtual)", "visible": 1},
                              "187": {"id": 187, "eng": "USA", "visible": 1},
                              "16": {"id": 16, "eng": "United Kingdom", "visible": 1},
                              "36": {"id": 36, "eng": "Canada", "visible": 1},
                              "62": {"id": 62, "eng": "Turkey", "visible": 1},
                              "13": {"id": 13, "eng": "Iran", "visible": 1},
                              "999": {"id": 999, "eng": "Atlantis", "visible": 1}})
        if action == "getServicesList":
            return _Response({"status": "success", "services": [
                {"code": "tg", "name": "Telegram"}, {"code": "wa", "name": "Whatsapp"},
                {"code": "zz", "name": "Something  else "}, {"code": "full", "name": "Full rent"},
                {"code": "pf", "name": "pof.com"}]})
        if action == "getNumberV2":
            return _Response(self.number)
        if action == "getStatus":
            return _Response(self.status)
        if action == "setStatus":
            return _Response("ACCESS_CANCEL")
        if action == "getBalance":
            return _Response("ACCESS_BALANCE:12.50")
        raise AssertionError(action)


@pytest.fixture
def hero(settings, monkeypatch):
    cache.clear()
    settings.PROVIDER_CREDENTIALS = {**settings.PROVIDER_CREDENTIALS,
                                     "herosms": {"api_key": KEY}}
    Country.objects.get_or_create(code="GH", defaults={"name": "Ghana"})
    Country.objects.get_or_create(code="US", defaults={"name": "United States"})
    Service.objects.get_or_create(slug="telegram", defaults={"name": "Telegram"})
    Service.objects.get_or_create(slug="whatsapp", defaults={"name": "WhatsApp"})
    fake = FakeHero()
    monkeypatch.setattr("apps.verification.herosms.requests.Session.request", fake)
    monkeypatch.setattr("apps.verification.pacing.wait_turn", lambda *a, **k: True)
    yield fake
    cache.clear()


def test_it_is_registered_but_off_without_a_key(settings):
    assert "herosms" in available_adapters()
    settings.PROVIDER_CREDENTIALS = {**settings.PROVIDER_CREDENTIALS, "herosms": {}}
    assert not HeroSmsProvider().is_configured
    with pytest.raises(ServiceUnavailable):
        HeroSmsProvider().create_order("telegram", "GH", "idem")


def test_it_is_not_synced_without_a_key():
    from config.celery import app

    assert "sync-herosms-catalog" not in app.conf.beat_schedule


def test_countries_are_matched_by_name_and_never_guessed(hero):
    Country.objects.get_or_create(code="CA", defaults={"name": "Canada"})  # matchable
    ids = HeroSmsProvider()._country_ids()
    assert ids["GH"] == "38" and ids["US"] == "187"   # the real USA, not the virtual one
    assert ids["GB"] == "16"                           # by alias
    assert "999" not in ids.values()                   # Atlantis: skipped
    assert ids["TR"] == "62"                           # not in our shop yet: added
    assert "13" not in ids.values()                    # sanctioned: never sold
    assert "36" not in ids.values()                    # Canada: owner stopped it
    names = {c.code: c.name for c in HeroSmsProvider().get_countries()}
    assert names["TR"] == "Turkey"
    assert names["GB"] == "United Kingdom"   # alias-only: named, never shown as "GB"


def test_every_herosms_service_is_offered_under_one_name(hero):
    Service.objects.get_or_create(slug="plentyoffish", defaults={"name": "Plenty Of Fish"})
    offerings = HeroSmsProvider().get_services()
    assert sorted((o.code, o.name, o.cost, o.available) for o in offerings
                  if o.country_code == "GH") == [
        ("plentyoffish", "Plenty Of Fish", Decimal("0.2"), True),   # a known duplicate
        ("something-else", "Something else", Decimal("0.1"), True),  # new to our shop
        ("telegram", "Telegram", Decimal("0.45"), True),
        ("whatsapp", "WhatsApp", Decimal("1.2"), False)]
    assert HeroSmsProvider()._code_for("something-else") == "zz"


def test_an_order_never_pays_more_than_the_quoted_price(hero):
    hero.number = {**hero.number, "activationEndTime": "2026-12-09 13:20:00"}
    order = HeroSmsProvider().create_order("telegram", "GH", "idem-1")
    buy = [c for c in hero.calls if c.get("action") == "getNumberV2"][0]
    assert buy == {"api_key": KEY, "action": "getNumberV2", "service": "tg", "country": "38",
                   "maxPrice": "0.45"}
    assert order.provider_order_id == "635468024"
    assert order.phone_number == "+233501234567"
    assert order.expires_at.isoformat() == "2026-12-09T10:20:00+00:00"   # Moscow -> UTC
    assert order.state == ProviderOrderState.WAITING_FOR_CODE


def test_a_sold_out_service_is_not_bought(hero):
    with pytest.raises(ProviderError) as refused:
        HeroSmsProvider().create_order("whatsapp", "GH", "idem-2")
    assert refused.value.provider_code == "Unavailable"
    assert not any(c.get("action") == "getNumberV2" for c in hero.calls)


@pytest.mark.parametrize("answer, code, operational", [
    ("NO_NUMBERS", "Unavailable", False),
    ("WRONG_MAX_PRICE:0.60", "Unavailable", False),
    ("NO_BALANCE", "NO_BALANCE", True),
])
def test_a_refused_purchase_raises(hero, answer, code, operational):
    hero.number = answer
    with pytest.raises(ProviderError) as refused:
        HeroSmsProvider().create_order("telegram", "GH", "idem-3")
    assert refused.value.provider_code == code
    assert refused.value.operational is operational


def test_status_code_and_cancel(hero):
    provider = HeroSmsProvider()
    provider.create_order("telegram", "GH", "idem-4")
    assert provider.get_order_status("635468024").state == ProviderOrderState.WAITING_FOR_CODE
    hero.status = "STATUS_OK:52341"
    status = provider.get_order_status("635468024")
    assert status.state == ProviderOrderState.CODE_RECEIVED and status.code.code == "52341"
    assert status.phone_number == "+233501234567"
    hero.status = "STATUS_CANCEL"
    assert provider.get_order_status("635468024").state == ProviderOrderState.CANCELLED
    assert provider.cancel_order("635468024") is True
    assert [c for c in hero.calls if c.get("action") == "setStatus"][0]["status"] == 8


def test_balance(hero):
    balance = HeroSmsProvider().get_balance()
    assert balance.available == Decimal("12.50") and balance.currency == "USD"


def test_the_key_never_reaches_an_error(hero, monkeypatch):
    def boom(*args, **kwargs):
        raise requests.ConnectionError(f"https://hero-sms.com/?api_key={KEY}")

    monkeypatch.setattr("apps.verification.herosms.requests.Session.request", boom)
    with pytest.raises(ProviderError) as failed:
        HeroSmsProvider().get_balance()
    assert KEY not in str(failed.value) and failed.value.__cause__ is None
    assert failed.value.__suppress_context__


def test_a_new_supplier_starts_behind_the_primary(hero):
    from apps.catalog.services import ensure_provider_row

    assert ensure_provider_row("herosms").priority == 200
    assert ensure_provider_row("herosms").resale_authorized is False


def test_the_price_is_the_cheapest_tier_with_numbers_not_the_listed_one(hero):
    """UK Telegram, 10 Dec 2026: $0.35 listed with none left; purchases capped
    at it were refused. The price is the first tier holding MIN_TIER_STOCK."""
    hero.tiers[("tg", "38")] = {"prices": {"default": 0.35}, "counts": {"total": 900},
                                "map": {"0.3868": 5, "0.3942": 743, "0.50": 900}}
    tg = next(o for o in HeroSmsProvider().get_services()
              if o.code == "telegram" and o.country_code == "GH")
    assert (tg.cost, tg.available_count) == (Decimal("0.3942"), 743)
    HeroSmsProvider().create_order("telegram", "GH", "k-tier")
    assert hero.calls[-1]["maxPrice"] == "0.3942"


def test_a_json_refusal_reads_like_the_plain_text_codes(hero, monkeypatch):
    hero.number = None
    real = hero.__call__

    def refuse(session, method, url, params=None, timeout=None, headers=None):
        if params and params.get("action") == "getNumberV2":
            return _Response({"title": "NO_NUMBERS", "details": "Try Later"}, status_code=404)
        if params and params.get("action") == "setStatus":
            return _Response({"title": "EARLY_CANCEL_DENIED"}, status_code=409)
        return real(method, url, params=params, timeout=timeout, headers=headers)

    monkeypatch.setattr("apps.verification.herosms.requests.Session.request", refuse)
    with pytest.raises(ProviderError) as refused:
        HeroSmsProvider().create_order("telegram", "GH", "k-json")
    assert refused.value.provider_code == "Unavailable"
    assert HeroSmsProvider().cancel_order("635468024") is False

"""Hubtel Direct Receive Money, against a fake shaped like its documented API."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from apps.common.errors import ProviderError
from apps.payments.models import Payment, PaymentStatus
from apps.payments.services import initiate_deposit, reconcile_payment
from apps.wallet.services import get_or_create_wallet

pytestmark = pytest.mark.django_db

ACCOUNT = "2020000"
URL = "/api/v1/payments/webhooks/hubtel/"


class FakeHubtel:
    def __init__(self):
        self.calls: list[dict] = []
        self.status: dict[str, dict] = {}   # ClientReference -> {"status", "amount"}
        self.receive_answer = None

    def __call__(self, method, url, auth=None, headers=None, timeout=None, json=None,  # noqa: A002
                 params=None):
        self.calls.append({"method": method, "url": url, "auth": auth, "json": json,
                           "params": params})
        if "/receive/mobilemoney" in url:
            ref = json["ClientReference"]
            self.status.setdefault(ref, {"status": "Unpaid", "amount": json["Amount"]})
            return _Response(self.receive_answer or {
                "ResponseCode": "0001", "Message": "Transaction pending.",
                "Data": {"TransactionId": "hub-1", "ClientReference": ref}})
        if "/status" in url:
            ref = params["clientReference"]
            row = self.status.get(ref)
            if row is None:
                return _Response({"responseCode": "4000", "message": "not found"})
            return _Response({"responseCode": "0000", "message": "Successful", "data": {
                "status": row["status"], "clientReference": ref, "amount": row["amount"],
                "transactionId": "hub-1"}})
        raise AssertionError(url)


class _Response:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


@pytest.fixture
def hubtel(settings, monkeypatch):
    settings.VERIFYGH = {**settings.VERIFYGH, "PAYMENT_PROVIDER": "hubtel",
                         "WEBHOOK_PROVIDERS": [], "REQUIRE_CATALOG_FOR_DEPOSIT": False}
    settings.PAYMENT_CREDENTIALS = {**settings.PAYMENT_CREDENTIALS, "hubtel": {
        "client_id": "api-id", "client_secret": "api-key", "merchant_account": ACCOUNT,
        "callback_url": "https://api.example.test/api/v1/payments/webhooks/hubtel/"}}
    fake = FakeHubtel()
    monkeypatch.setattr("apps.payments.hubtel.requests.Session.request", fake)
    return fake


def deposit(user, network="MTN", amount="10.00"):
    return initiate_deposit(user=user, amount=Decimal(amount), phone="+233241234567",
                            network=network)


def callback(api, client_ref, code="0000"):
    body = {"ResponseCode": code, "Message": "success" if code == "0000" else "failed",
            "Data": {"ClientReference": client_ref, "Amount": 10.0, "TransactionId": "hub-1"}}
    return api.post(URL, data=json.dumps(body), content_type="application/json")


def test_a_deposit_sends_the_documented_request_and_waits_for_the_prompt(hubtel, user):
    payment = deposit(user)
    assert payment.status == PaymentStatus.PHONE_AUTH
    call = hubtel.calls[0]
    assert call["url"] == ("https://rmp.hubtel.com/merchantaccount/merchants/"
                           f"{ACCOUNT}/receive/mobilemoney")
    assert call["auth"] == ("api-id", "api-key")
    body = call["json"]
    assert body["CustomerMsisdn"] == "233241234567" and body["Channel"] == "mtn-gh"
    assert body["Amount"] == 10.0 and body["ClientReference"] == payment.reference.replace("-", "")
    assert body["PrimaryCallbackUrl"].endswith("/webhooks/hubtel/")


@pytest.mark.parametrize("network,channel", [("TELECEL", "vodafone-gh"), ("AT", "tigo-gh")])
def test_each_network_uses_its_channel(hubtel, user, network, channel):
    deposit(user, network=network)
    assert hubtel.calls[0]["json"]["Channel"] == channel


def test_a_refused_request_fails_the_payment_and_hides_hubtels_words(hubtel, user):
    hubtel.receive_answer = {"ResponseCode": "4101", "Message": "Business not set up"}
    with pytest.raises(ProviderError) as raised:
        deposit(user)
    assert "Business" not in str(raised.value)
    assert Payment.objects.get().status == PaymentStatus.FAILED


def test_a_callback_credits_only_once_the_status_check_says_paid(hubtel, user, api):
    payment = deposit(user)
    ref = payment.reference.replace("-", "")

    assert callback(api, ref).status_code == 200   # claims success; status says Unpaid
    assert get_or_create_wallet(user).balance == Decimal("0.00")

    hubtel.status[ref]["status"] = "Paid"
    assert callback(api, ref).status_code == 200
    assert callback(api, ref).status_code == 200   # a replay credits nothing more
    payment.refresh_from_db()
    assert payment.status == PaymentStatus.SUCCESS
    assert get_or_create_wallet(user).balance == Decimal("10.00")


def test_a_forged_failure_callback_does_not_fail_a_pending_payment(hubtel, user, api):
    payment = deposit(user)
    callback(api, payment.reference.replace("-", ""), code="2001")
    payment.refresh_from_db()
    assert payment.status == PaymentStatus.PHONE_AUTH


def test_reconciliation_credits_a_payment_whose_callback_never_came(hubtel, user):
    payment = deposit(user)
    hubtel.status[payment.reference.replace("-", "")]["status"] = "Paid"
    reconcile_payment(payment)
    payment.refresh_from_db()
    assert payment.status == PaymentStatus.SUCCESS
    assert get_or_create_wallet(user).balance == Decimal("10.00")


def test_a_status_answer_for_another_payment_is_refused(hubtel, user, monkeypatch):
    from apps.payments.hubtel import HubtelProvider

    payment = deposit(user)
    hubtel.status["VGHPAYOTHER123"] = {"status": "Paid", "amount": 10.0}
    monkeypatch.setattr("apps.payments.hubtel.client_reference", lambda ref: "VGHPAYOTHER123")
    with pytest.raises(ProviderError):
        HubtelProvider().fetch_charge(payment.reference)


def test_unconfigured_it_refuses_to_start_and_reports_unhealthy(settings):
    from apps.common.errors import ServiceUnavailable
    from apps.payments.hubtel import HubtelProvider

    settings.PAYMENT_CREDENTIALS = {**settings.PAYMENT_CREDENTIALS, "hubtel": {}}
    provider = HubtelProvider()
    assert provider.health_check() is False
    with pytest.raises(ServiceUnavailable):
        provider.initiate_charge(amount=Decimal("1.00"), currency="GHS", phone="+233241234567",
                                 network="MTN", reference="VGH-PAY-AAAA1111")


def test_the_implemented_list_matches_what_the_adapters_report():
    from apps.payments.implemented import IMPLEMENTED_PAYMENT_PROVIDERS
    from apps.payments.registry import available_adapters, get_payment_provider

    for key in available_adapters():
        implemented = getattr(get_payment_provider(key), "is_implemented", True)
        assert implemented == (key in IMPLEMENTED_PAYMENT_PROVIDERS), key

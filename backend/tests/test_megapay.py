"""MegaPay direct MoMo prompts, against a fake shaped like its documented API."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from decimal import Decimal

import pytest

from apps.common.errors import ProviderError
from apps.payments.models import Payment, PaymentStatus
from apps.payments.services import initiate_deposit, reconcile_payment
from apps.wallet.services import get_or_create_wallet

pytestmark = pytest.mark.django_db

URL = "/api/v1/payments/webhooks/megapay/"
SECRET = "whsec_test"


class FakeMegaPay:
    def __init__(self):
        self.calls: list[dict] = []
        self.payments: dict[str, dict] = {}   # id -> payment object
        self.create_answer = None              # (status_code, payload) override

    def __call__(self, method, url, json=None, params=None, headers=None, timeout=None):  # noqa: A002
        self.calls.append({"method": method, "url": url, "json": json, "headers": headers})
        if method == "POST" and url.endswith("/payments"):
            if self.create_answer:
                return _Response(*self.create_answer)
            pid = f"txn_{len(self.payments) + 1}"
            self.payments[pid] = {"id": pid, "object": "payment", "status": "pending",
                                  "amount": json["amount"], "currency": "GHS", "livemode": True,
                                  "reference": json["reference"]}
            return _Response(201, {**self.payments[pid], "stage": "awaiting_authorization"})
        if method == "GET" and "/payments/" in url:
            row = self.payments.get(url.rsplit("/", 1)[1])
            return _Response(200, row) if row else _Response(404, {"error": {"code": "not_found"}})
        if method == "GET" and url.endswith("/payments"):
            return _Response(200, {"object": "list", "data": list(self.payments.values())})
        raise AssertionError(url)


class _Response:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


@pytest.fixture
def megapay(settings, monkeypatch):
    settings.VERIFYGH = {**settings.VERIFYGH, "PAYMENT_PROVIDER": "megapay",
                         "WEBHOOK_PROVIDERS": [], "REQUIRE_CATALOG_FOR_DEPOSIT": False}
    settings.PAYMENT_CREDENTIALS = {**settings.PAYMENT_CREDENTIALS, "megapay": {
        "secret_key": "mp_live_sk_x", "webhook_secret": SECRET}}
    fake = FakeMegaPay()
    monkeypatch.setattr("apps.payments.megapay.requests.Session.request", fake)
    return fake


def deposit(user, network="MTN", amount="10.00"):
    return initiate_deposit(user=user, amount=Decimal(amount), phone="+233241234567",
                            network=network)


def webhook(api, payment, kind="payment.successful", secret=SECRET, stamp=None):
    body = json.dumps({"id": "evt_1", "type": kind, "livemode": True, "created": 1,
                       "data": {"id": payment.provider_reference, "object": "payment",
                                "status": "successful", "amount": 1000, "currency": "GHS",
                                "reference": payment.reference}}).encode()
    stamp = str(stamp or int(time.time()))
    sig = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return api.post(URL, data=body, content_type="application/json",
                    HTTP_MEGAPAY_SIGNATURE=f"t={stamp},v1={sig}")


def test_a_deposit_sends_the_documented_direct_request(megapay, user):
    payment = deposit(user)
    assert payment.status == PaymentStatus.PHONE_AUTH
    call = megapay.calls[0]
    assert call["url"] == "https://www.megapaymerchant.com/api/v1/payments"
    assert call["headers"]["Authorization"] == "Bearer mp_live_sk_x"
    assert call["headers"]["Idempotency-Key"] == payment.reference
    body = call["json"]
    assert body["direct"] is True and body["amount"] == 1000 and body["channel"] == "MTN"
    assert body["customer"]["phone"] == "0241234567" and body["reference"] == payment.reference


@pytest.mark.parametrize("network,channel", [("TELECEL", "TELECEL"), ("AT", "AT")])
def test_each_network_uses_its_channel(megapay, user, network, channel):
    deposit(user, network=network)
    assert megapay.calls[0]["json"]["channel"] == channel


def test_an_sms_check_sends_the_customer_to_megapays_page_only(megapay, user, api):
    megapay.create_answer = (201, {"id": "txn_9", "status": "initiated", "stage": "otp_required",
                                   "checkout_url": "https://megapaymerchant.com/checkout/txn_9"})
    payment = deposit(user)
    assert payment.status == PaymentStatus.PENDING
    assert payment.metadata["checkout_url"] == "https://megapaymerchant.com/checkout/txn_9"

    megapay.create_answer = (201, {"id": "txn_8", "stage": "otp_required",
                                   "checkout_url": "https://evil.example/checkout"})
    with pytest.raises(ProviderError):
        deposit(user, amount="11.00")


def test_a_refused_request_fails_the_payment_and_hides_megapays_words(megapay, user):
    megapay.create_answer = (403, {"error": {"code": "merchant_not_approved",
                                             "message": "Merchant not approved"}})
    with pytest.raises(ProviderError) as raised:
        deposit(user)
    assert "approved" not in str(raised.value)
    assert Payment.objects.get().status == PaymentStatus.FAILED


def test_a_signed_webhook_credits_only_once_the_payment_says_successful(megapay, user, api):
    payment = deposit(user)
    assert webhook(api, payment).status_code == 200      # claims success; payment says pending
    assert get_or_create_wallet(user).balance == Decimal("0.00")

    megapay.payments[payment.provider_reference]["status"] = "successful"
    assert webhook(api, payment).status_code == 200
    assert webhook(api, payment).status_code == 200      # a replay credits nothing more
    payment.refresh_from_db()
    assert payment.status == PaymentStatus.SUCCESS
    assert get_or_create_wallet(user).balance == Decimal("10.00")


def test_a_badly_signed_or_stale_webhook_changes_nothing(megapay, user, api):
    payment = deposit(user)
    megapay.payments[payment.provider_reference]["status"] = "successful"
    webhook(api, payment, secret="whsec_wrong")
    webhook(api, payment, stamp=int(time.time()) - 600)
    assert get_or_create_wallet(user).balance == Decimal("0.00")


def test_reconciliation_credits_a_payment_whose_webhook_never_came(megapay, user):
    payment = deposit(user)
    megapay.payments[payment.provider_reference]["status"] = "successful"
    reconcile_payment(payment)
    payment.refresh_from_db()
    assert payment.status == PaymentStatus.SUCCESS
    assert get_or_create_wallet(user).balance == Decimal("10.00")


@pytest.mark.parametrize("field,value", [("reference", "VGH-PAY-OTHER"), ("livemode", False),
                                         ("currency", "USD")])
def test_a_success_that_does_not_match_is_held_not_credited(megapay, user, field, value):
    payment = deposit(user)
    megapay.payments[payment.provider_reference].update({"status": "successful", field: value})
    reconcile_payment(payment)
    assert get_or_create_wallet(user).balance == Decimal("0.00")


def test_a_timed_out_create_is_found_by_reference(megapay, user):
    from apps.payments.megapay import MegaPayProvider

    payment = deposit(user)
    pid = payment.provider_reference
    Payment.objects.filter(pk=payment.pk).update(provider_reference="")
    megapay.payments[pid]["status"] = "successful"
    assert MegaPayProvider().fetch_charge(payment.reference).provider_reference == pid

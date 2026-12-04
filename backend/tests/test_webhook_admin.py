"""Admin > failed payment callbacks: see them, retry them, dismiss the harmless ones.

4 Dec 2026: the overview said "51 webhooks failed to process" with no way to
see which, retry them or clear them. Customer money may sit behind any one.
"""

from __future__ import annotations

import json

import pytest
from rest_framework.test import APIClient

from apps.audit.models import AdminAction
from apps.payments.models import PaymentStatus, PaymentWebhookEvent
from apps.wallet.services import get_or_create_wallet
from tests.test_moolre import URL, callback, deposit, moolre  # noqa: F401

pytestmark = pytest.mark.django_db

LIST = "/api/v1/admin/webhook-events/"
ADMIN_PASSWORD = "Correct-Horse-Battery-3"


@pytest.fixture
def raw_api():
    """Lets a webhook answer 5xx instead of raising into the test."""
    return APIClient(raise_request_exception=False)


def _fail_once(monkeypatch):
    from apps.payments import services

    real = services._credit_payment
    calls = {"n": 0}

    def flaky(payment, event):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database went away")
        return real(payment, event)

    monkeypatch.setattr(services, "_credit_payment", flaky)


def test_a_callback_that_failed_to_credit_is_listed_retried_and_credited_once(
        moolre, user, raw_api, admin_user, auth, monkeypatch):  # noqa: F811
    payment = deposit(user)
    moolre.tx[payment.reference]["txstatus"] = 1
    _fail_once(monkeypatch)
    assert callback(raw_api, payment.reference).status_code >= 500
    assert get_or_create_wallet(user).balance == 0

    client = auth(admin_user, ADMIN_PASSWORD)
    listed = client.get(LIST).data
    assert listed["count"] == 1
    row = listed["results"][0]
    assert "database went away" in row["error"]
    assert row["payment"]["reference"] == payment.reference
    assert row["payment"]["credited"] is False

    retried = client.post(f"{LIST}{row['id']}/retry/").data
    assert retried["applied"] == 1 and retried["still_failing"] == 0
    assert get_or_create_wallet(user).balance == 10
    payment.refresh_from_db()
    assert payment.status == PaymentStatus.SUCCESS

    # Gone from the list, and a second retry cannot credit again.
    assert client.get(LIST).data["count"] == 0
    assert client.post(f"{LIST}{row['id']}/retry/").status_code == 404
    assert client.post(f"{LIST}retry/").data["retried"] == 0
    assert get_or_create_wallet(user).balance == 10
    assert client.get("/api/v1/admin/health/").data["unprocessed_webhooks"] == 0
    assert AdminAction.objects.filter(action="WEBHOOK_RETRY").exists()


def _unparsed(api):
    body = {"status": 1, "code": "P01",
            "data": {"txstatus": 1, "secret": "ci-callback-secret-not-real", "amount": "5.00"}}
    return api.post(URL, data=json.dumps(body), content_type="application/json")


def test_an_unreadable_callback_is_grouped_and_can_be_dismissed_with_a_reason(
        moolre, api, admin_user, auth):  # noqa: F811
    _unparsed(api)
    client = auth(admin_user, ADMIN_PASSWORD)
    listed = client.get(LIST).data
    assert listed["count"] == 1
    assert listed["groups"][0]["event_type"] == "unparsed"
    assert "no external reference" in listed["groups"][0]["error"]
    event_id = listed["results"][0]["id"]

    # Retrying an unreadable one is safe and leaves it listed.
    assert client.post(f"{LIST}retry/").data["applied"] == 0
    assert client.get(LIST).data["count"] == 1

    assert client.post(f"{LIST}{event_id}/dismiss/", {"note": "x"}).status_code == 400
    done = client.post(f"{LIST}{event_id}/dismiss/",
                       {"note": "Moolre notice with no payment reference"}, format="json")
    assert done.status_code == 200
    assert client.get(LIST).data["count"] == 0
    event = PaymentWebhookEvent.objects.get(pk=event_id)
    assert event.processed and "Moolre notice" in event.processing_error
    assert AdminAction.objects.filter(action="WEBHOOK_DISMISS").count() == 1


def test_a_callback_for_an_open_payment_cannot_be_dismissed(
        moolre, user, raw_api, admin_user, auth, monkeypatch):  # noqa: F811
    payment = deposit(user)
    moolre.tx[payment.reference]["txstatus"] = 1
    _fail_once(monkeypatch)
    callback(raw_api, payment.reference)
    client = auth(admin_user, ADMIN_PASSWORD)
    event_id = client.get(LIST).data["results"][0]["id"]
    refused = client.post(f"{LIST}{event_id}/dismiss/", {"note": "looks fine to me"},
                          format="json")
    assert refused.status_code == 400
    assert get_or_create_wallet(user).balance == 0


def test_support_can_look_but_not_retry_or_dismiss(moolre, api, support_user, auth):  # noqa: F811
    _unparsed(api)
    client = auth(support_user, "Correct-Horse-Battery-4")
    listed = client.get(LIST)
    assert listed.status_code == 200
    event_id = listed.data["results"][0]["id"]
    assert client.post(f"{LIST}retry/").status_code == 403
    assert client.post(f"{LIST}{event_id}/dismiss/", {"note": "not mine to decide"},
                       format="json").status_code == 403

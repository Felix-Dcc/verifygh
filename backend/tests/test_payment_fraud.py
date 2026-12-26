"""Automatic bans for payment-prompt fraud (the Dec 2026 attack)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.audit.models import AuditLog
from apps.payments.models import Payment, PaymentStatus

pytestmark = pytest.mark.django_db

PASSWORD = "Correct-Horse-Battery-9"
ATTACK_IP = "154.161.10.10"


def account(name, **extra):
    return User.objects.create_user(email=f"{name}@example.com", password=PASSWORD,
                                    is_email_verified=True, **extra)


def client_for(user, ip=ATTACK_IP):
    client = APIClient(REMOTE_ADDR=ip)
    client.force_authenticate(user)
    return client


def top_up(client, amount, phone):
    response = client.post("/api/v1/payments/deposit/", {"amount": amount, "phone": phone},
                           format="json")
    # The attack's tries end as failed; pending ones would hit another limit first.
    Payment.objects.filter(status=PaymentStatus.PENDING).update(status=PaymentStatus.FAILED)
    return response


def attack(name, ip=ATTACK_IP):
    user = account(name)
    client = client_for(user, ip)
    answers = [top_up(client, "100.00", f"02412345{n}") for n in ("60", "61", "61")]
    user.refresh_from_db()
    return user, answers


def test_the_attack_pattern_is_banned_before_the_third_prompt(db):
    user, answers = attack("bot")
    assert [answer.status_code for answer in answers] == [201, 201, 403]
    assert answers[-1].data["error"]["code"] == "ACCOUNT_SUSPENDED"
    assert Payment.objects.filter(user=user).count() == 2
    assert user.is_suspended and ATTACK_IP in user.suspension_reason
    assert AuditLog.objects.get(action="USER_AUTO_BANNED").metadata["ip_addresses"] == [ATTACK_IP]


def test_a_ban_ends_the_session_and_blocks_sign_in(api):
    user = account("bot")
    login = {"email": user.email, "password": PASSWORD}
    assert api.post("/api/v1/auth/login/", login, format="json").status_code == 200
    before = User.objects.get(pk=user.pk).token_version
    client = client_for(user)
    for n in ("60", "61", "62"):
        top_up(client, "100.00", f"02412345{n}")
    assert User.objects.get(pk=user.pk).token_version > before
    assert APIClient().post("/api/v1/auth/login/", login, format="json").status_code == 403


def test_a_smaller_amount_to_three_numbers_is_banned_too(db):
    user = account("bot")
    client = client_for(user)
    codes = [top_up(client, "40.00", f"02412345{n}").status_code for n in ("60", "61", "62")]
    assert codes == [201, 201, 403]


@pytest.mark.parametrize("tries", [
    [("100.00", "60")] * 4,                                # one number, retried
    [("20.00", "60"), ("20.00", "61"), ("20.00", "62")],   # usual amounts, mistyped number
])
def test_an_unlucky_new_customer_is_not_banned(db, tries):
    user = account("newcomer")
    client = client_for(user)
    assert {top_up(client, amount, f"02412345{n}").status_code for amount, n in tries} == {201}
    user.refresh_from_db()
    assert not user.is_suspended


@pytest.mark.parametrize("trust", ["paid", "unbanned"])
def test_paying_and_unbanned_customers_are_never_banned(db, admin_user, trust):
    user = account("customer")
    if trust == "paid":
        Payment.objects.create(user=user, reference="VGH-PAY-OLD", provider="mock",
                               amount=Decimal("20.00"), phone="+233241234560", network="MTN",
                               status=PaymentStatus.SUCCESS)
    else:
        staff = client_for(admin_user, "10.0.0.1")
        for step in ("suspend", "unsuspend"):
            assert staff.post(f"/api/v1/admin/users/{user.pk}/{step}/",
                              {"reason": "Checked by hand"}, format="json").status_code == 200
        user.refresh_from_db()
    client = client_for(user)
    codes = [top_up(client, "100.00", f"02412345{n}").status_code for n in ("60", "61", "62")]
    assert codes == [201, 201, 201]
    user.refresh_from_db()
    assert not user.is_suspended


def test_an_address_with_two_banned_accounts_is_closed_to_new_accounts_only(db):
    attack("bot1")
    assert top_up(client_for(account("early")), "20.00", "0241234570").status_code == 201
    attack("bot2")

    refused = top_up(client_for(account("late")), "20.00", "0241234571")
    assert refused.status_code == 429
    assert refused.data["error"]["code"] == "NETWORK_BLOCKED"
    assert top_up(client_for(account("elsewhere"), "154.161.99.99"), "20.00",
                  "0241234572").status_code == 201

    regular = account("regular")
    Payment.objects.create(user=regular, reference="VGH-PAY-REG", provider="mock",
                           amount=Decimal("20.00"), phone="+233241234573", network="MTN",
                           status=PaymentStatus.SUCCESS)
    assert top_up(client_for(regular), "20.00", "0241234573").status_code == 201

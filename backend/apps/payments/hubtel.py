"""Hubtel Direct Receive Money adapter (Ghana Mobile Money).

Built from Hubtel's official developer docs (developers.hubtel.com, read
14 Dec 2026):

    POST https://rmp.hubtel.com/merchantaccount/merchants/{account}/receive/mobilemoney
         - sends the network's approval prompt to the payer's phone
    GET  https://api-txnstatus.hubtel.com/transactions/{account}/status?clientReference=
         - the authoritative status: Paid, Unpaid or Refunded
    callback - JSON POST to the PrimaryCallbackUrl sent with each request

Auth is HTTP Basic with the API ID and API key (scope
`mobilemoney-receive-direct`); `{account}` is the POS Sales collection
account. Both endpoints only answer allowlisted server IPs.

Callbacks are NOT signed (Hubtel's v1 contract has no signature; the sandbox's
Hubtel-Signature header is not a production guarantee). So a callback is only a
prompt to ask the status endpoint, and only that answer settles a payment - a
forged callback can never credit a wallet. It cannot fail one either: "Unpaid"
stays pending and the payment expires on its own clock.
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal, InvalidOperation

import requests
from django.conf import settings

from apps.accounts.constants import MomoNetwork
from apps.common.errors import ProviderError, ServiceUnavailable
from apps.common.idempotency import derive
from apps.common.logging import mask_phone
from apps.payments.base import ChargeDTO, ChargeStatus, PaymentProvider, WebhookEventDTO

logger = logging.getLogger("verifygh.payments.hubtel")

REQUEST_TIMEOUT = 30
RECEIVE_URL = "https://rmp.hubtel.com/merchantaccount/merchants/{account}/receive/mobilemoney"
STATUS_URL = "https://api-txnstatus.hubtel.com/transactions/{account}/status"
DEFAULT_CALLBACK_URL = "https://api.getverifygh.com/api/v1/payments/webhooks/hubtel/"

#: Hubtel's channel names. Telecel keeps its old Vodafone name.
NETWORK_CHANNELS = {
    MomoNetwork.MTN: "mtn-gh",
    MomoNetwork.TELECEL: "vodafone-gh",
    MomoNetwork.AT: "tigo-gh",
}
ACCEPTED = "0001"  # prompt sent; the callback carries the final state
#: Status endpoint values. Anything else stays pending: an unknown word must
#: never read as money received.
STATUS_MAP = {"paid": ChargeStatus.SUCCESS, "refunded": ChargeStatus.FAILED}

PROMPT_INSTRUCTIONS = "Approve the prompt on your phone and enter your Mobile Money PIN."


def client_reference(reference: str) -> str:
    """VGH-PAY-AB12CD34 -> VGHPAYAB12CD34: Hubtel takes letters and digits only."""
    return "".join(ch for ch in reference if ch.isalnum())


def our_reference(client_ref: str) -> str:
    """The inverse of client_reference, for the VGH-PAY-xxxxxxxx shape we issue."""
    ref = str(client_ref or "")
    return f"VGH-PAY-{ref[6:]}" if ref.startswith("VGHPAY") and len(ref) > 6 else ref


def msisdn(phone: str) -> str:
    """+233241234567 / 0241234567 -> 233241234567."""
    digits = "".join(ch for ch in str(phone or "") if ch.isdigit())
    if digits.startswith("0") and len(digits) == 10:
        return "233" + digits[1:]
    return digits


def _money(value) -> Decimal | None:
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        return None


class HubtelProvider(PaymentProvider):
    key = "hubtel"
    display_name = "Hubtel Mobile Money"
    supported_networks = (MomoNetwork.MTN, MomoNetwork.TELECEL, MomoNetwork.AT)

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        credentials = settings.PAYMENT_CREDENTIALS.get("hubtel", {})
        self.api_id = str(credentials.get("client_id") or "")
        self.api_key = str(credentials.get("client_secret") or "")
        self.account = str(credentials.get("merchant_account") or "")
        self.callback_url = str(credentials.get("callback_url") or DEFAULT_CALLBACK_URL)
        self._session = requests.Session()

    @property
    def is_implemented(self) -> bool:
        return True

    @property
    def is_configured(self) -> bool:
        return bool(self.api_id and self.api_key and self.account)

    # -- transport -------------------------------------------------------

    def _send(self, method: str, url: str, **kwargs) -> dict:
        if not self.is_configured:
            raise ServiceUnavailable("Mobile Money payments are not available right now.",
                                     code="PAYMENT_PROVIDER_NOT_CONFIGURED")
        try:
            response = self._session.request(method, url, auth=(self.api_id, self.api_key),
                                             headers={"Accept": "application/json"},
                                             timeout=REQUEST_TIMEOUT, **kwargs)
        except requests.Timeout as exc:
            # Not a failure: the request may have been taken. The status check
            # by our reference decides, never this path.
            logger.warning("hubtel_timeout", extra={"method": method})
            raise ProviderError("The payment provider did not respond in time.") from exc
        except requests.RequestException as exc:
            logger.warning("hubtel_transport_error", extra={"method": method})
            raise ProviderError("We could not reach the payment provider.") from exc
        if response.status_code == 403:
            # Hubtel answers 403 to a server IP it has not allowlisted.
            logger.error("hubtel_forbidden_ip_not_allowlisted")
        if response.status_code == 429:
            raise ServiceUnavailable("The payment provider is busy. Please try again shortly.",
                                     code="PAYMENT_PROVIDER_RATE_LIMITED")
        try:
            payload = response.json()
        except ValueError as exc:
            logger.error("hubtel_unreadable", extra={"http_status": response.status_code})
            raise ProviderError("The payment provider returned an unreadable response.") from exc
        if not isinstance(payload, dict):
            raise ProviderError("The payment provider returned an unreadable response.")
        return payload

    def _refuse(self, payload: dict, what: str, reference: str) -> ProviderError:
        code = str(payload.get("ResponseCode") or payload.get("responseCode") or "")
        # The provider's wording is for staff, never the customer.
        logger.error("hubtel_error", extra={
            "operation": what, "reference": reference, "provider_code": code[:20],
            "provider_message": str(payload.get("Message") or payload.get("message") or "")[:200],
        })
        error = ProviderError("The payment could not be started. Please try again.")
        error.provider_code = code
        return error

    # -- charges ---------------------------------------------------------

    def initiate_charge(self, *, amount: Decimal, currency: str, phone: str, network: str,
                        reference: str, email: str = "",
                        metadata: dict | None = None) -> ChargeDTO:
        channel = NETWORK_CHANNELS.get(network)
        if channel is None:
            raise ProviderError("That mobile money network is not supported yet.")
        logger.info("hubtel_charge_initiating", extra={
            "reference": reference, "network": network, "phone": mask_phone(phone)})
        body = {
            "CustomerName": "VerifyGH customer",
            "CustomerMsisdn": msisdn(phone),
            "Channel": channel,
            "Amount": float(Decimal(amount).quantize(Decimal("0.01"))),
            "PrimaryCallbackUrl": self.callback_url,
            "Description": "VerifyGH wallet top-up",
            "ClientReference": client_reference(reference),
        }
        if email:
            body["CustomerEmail"] = email
        payload = self._send("POST", RECEIVE_URL.format(account=self.account), json=body)
        if str(payload.get("ResponseCode") or "") not in (ACCEPTED, "0000"):
            raise self._refuse(payload, "receive", reference)
        data = payload.get("Data") if isinstance(payload.get("Data"), dict) else {}
        # Even "0000" here only says the request was taken: money is settled
        # by the status endpoint alone.
        return ChargeDTO(provider_reference=reference, status=ChargeStatus.PHONE_AUTH_REQUIRED,
                         amount=amount, instructions=PROMPT_INSTRUCTIONS,
                         raw={"code": str(payload.get("ResponseCode")),
                              "transaction_id": str(data.get("TransactionId") or "")[:64]})

    def fetch_charge(self, reference: str) -> ChargeDTO:
        payload = self._send("GET", STATUS_URL.format(account=self.account),
                             params={"clientReference": client_reference(reference)})
        data = payload.get("data")
        if str(payload.get("responseCode") or "") != "0000" or not isinstance(data, dict):
            raise self._refuse(payload, "status", reference)
        if our_reference(str(data.get("clientReference") or "")) != reference:
            # Never settle one payment with another's answer.
            raise self._refuse(payload, "status-mismatch", reference)
        word = str(data.get("status") or "").strip().lower()
        status = STATUS_MAP.get(word, ChargeStatus.PROCESSING)
        return ChargeDTO(
            provider_reference=reference, status=status,
            amount=_money(data.get("amount")) if status == ChargeStatus.SUCCESS else None,
            failure_reason="The payment was refunded." if word == "refunded" else "",
            raw={"status": word[:20], "transaction_id": str(data.get("transactionId") or "")[:64]},
        )

    # -- callbacks -------------------------------------------------------

    def verify_webhook(self, raw_body: bytes, headers: dict) -> bool:
        """Hubtel does not sign callbacks, so there is nothing to verify here.

        Accepting it is safe only because parse_webhook never believes the
        body: it asks the status endpoint, and that answer alone settles.
        """
        return True

    def parse_webhook(self, raw_body: bytes, headers: dict) -> WebhookEventDTO:
        try:
            payload = json.loads(raw_body.decode("utf-8"))
            data = payload.get("Data") or {}
            claimed = str(payload.get("ResponseCode") or "")
            reference = our_reference(str(data.get("ClientReference") or ""))
        except (ValueError, UnicodeDecodeError, AttributeError) as exc:
            raise ProviderError("Unreadable webhook payload.") from exc
        if not reference:
            raise ProviderError("The callback carries no client reference.")

        try:
            confirmed = self.fetch_charge(reference)
            status, amount, reason = confirmed.status, confirmed.amount, confirmed.failure_reason
        except (ProviderError, ServiceUnavailable):
            # Could not confirm: record it and change nothing. The reconcile
            # sweep asks again shortly.
            logger.warning("hubtel_webhook_unconfirmed", extra={"reference": reference})
            status, amount, reason = ChargeStatus.PROCESSING, None, ""

        return WebhookEventDTO(
            event_id=derive("hubtel", reference, claimed, status.value,
                            str(data.get("TransactionId") or "")),
            event_type=f"payment.{claimed or 'unknown'}",
            reference=reference, provider_reference=reference, status=status,
            amount=amount, failure_reason=reason,
            raw={"ResponseCode": claimed,
                 "Data": {"ClientReference": client_reference(reference),
                          "TransactionId": data.get("TransactionId")}},
        )

    def health_check(self) -> bool:
        return self.is_configured

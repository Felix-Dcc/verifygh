"""5SIM adapter: one-time activation numbers from many countries.

Built 5 Dec 2026 from 5SIM's published API reference (5sim.net/docs), and
nothing else:

    GET /v1/guest/countries       {name: {iso: {"gh": 1}, prefix: {"+233": 1},
                                   text_en, <operator>: {activation: 1}, ...}}
    GET /v1/guest/prices?country= {country: {product: {operator:
                                   {cost, count, rate}}}}
    GET /v1/user/buy/activation/{country}/{operator}/{product}
                                  -> {id, phone, operator, product, price,
                                      status, expires, sms, created_at, country}
                                  "no free phones" (200, plain text);
                                  400 "not enough user balance", "not enough
                                  rating", "bad country", "bad operator", ...
    GET /v1/user/check/{id}       same order shape; sms: [{created_at, date,
                                  sender, text, code}]
    GET /v1/user/cancel/{id}      400 "order has sms" / "order expired" / ...
    GET /v1/user/profile          {balance, frozen_balance, rating, ...}
    GET /v1/user/reuse/{product}/{number}   another code on the same number
                                  (digits only); 400 "reuse not possible",
                                  "reuse false", "reuse expired", ...
    GET /v1/user/ban/{id}         report a number that did not work; same
                                  order shape, status BANNED

Statuses: PENDING, RECEIVED (waiting for SMS), CANCELED, TIMEOUT, FINISHED,
BANNED. A number waits 15 minutes for a code. The token goes in an
`Authorization: Bearer` header, never in a URL.

**Prices are in US dollars.** The reference names no currency; the site and
the guest price list are in dollars (e.g. a US WhatsApp number at 1.92).

**The operator is ours to choose.** Each country is split into operators
("virtual28", "vodafone", ...), each with its own price, stock and `rate`, the
share of orders that got a code. We buy from the in-stock operator with the
best rate (then the cheapest), so a customer gets the number most likely to
work, at the price the shop listed for it.

**A code is proven by a message,** never by a status: an order shows the
code only once `sms` holds one.

**No idempotency key.** 5SIM documents none, so a timeout after it issued a
number leaves that number billed with no id returned to us. As with SMSPool and
OnlineSim, `Order.idempotency_key` still stops a customer retry buying twice,
and the loss is one number's price.

**AUTHORISATION.** 5SIM's terms on reselling are unread. Staff record written
permission in Admin > Providers (`resale_authorized`) before anything is sold
through it.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.common.errors import ProviderError, ServiceUnavailable
from apps.verification import pacing
from apps.verification.base import (
    AvailabilityDTO,
    BalanceDTO,
    CodeDTO,
    ProviderCountryDTO,
    ProviderOrderDTO,
    ProviderOrderState,
    ProviderServiceDTO,
    VerificationProvider,
)

logger = logging.getLogger("verifygh.provider.fivesim")

REQUEST_TIMEOUT = 20
CATALOGUE_CACHE_SECONDS = 6 * 3600
PRICES_CACHE_SECONDS = 60
#: The whole catalogue, ~152 paced calls; inside the sync task's own 330 s
#: soft limit (config/celery.py), with time left to write the rows.
SYNC_TIME_BUDGET_SECONDS = 240

#: Refusals that are ours to fix (top up, rating), not the customer's bad luck.
OPERATIONAL_ERRORS = {"not enough user balance", "not enough rating"}

#: Our slug -> 5SIM's product, where they differ. The rest already match.
PRODUCTS = {
    "x": "twitter",
    # Same service, longer name at 5SIM (checked against our catalogue, 6 Dec).
    "cathaypacific": "cathay", "chispa": "chispadatinglatinos", "claude": "claudeai",
    "crumbl": "crumblcookies", "dewu": "dewupoizon", "dunkindonuts": "dunkin",
    "efsane": "efsanetr", "freecoinai": "freecoin", "freelancer": "freelancercom",
    "grab": "grabtaxi", "handshake": "handshakeai", "i-say": "ipsosisay",
    "pawnsapp": "pawns", "perplexityai": "perplexity", "ulysai": "ulys",
    "userlytics": "userlyticssecurity",
}

#: Where 5SIM's English name is not the country's ("England" for the UK).
#: Only used for a country we do not have yet; existing names are kept.
COUNTRY_NAMES = {"GB": "United Kingdom", "US": "United States", "PR": "Puerto Rico",
                 "SV": "El Salvador", "SC": "Seychelles", "SZ": "Eswatini"}

#: shortcut: 5SIM publishes no reuse window, only "reuse expired" when it has
#: closed. We offer "use again" for this long after the code; a refusal is
#: refunded like any failed purchase. Shorten once their real window is known.
REUSE_WINDOW = timedelta(hours=24)
#: How long a 5SIM number waits for its code: 20 minutes from purchase (order
#: 1157286539 on 6 Dec 2026: bought 15:57:28, expires 16:17:33). Only shown
#: before buying; a bought order follows the exact `expires` 5SIM returns.
NUMBER_LIFETIME_MINUTES = 20
OUR_SLUGS = {product: slug for slug, product in PRODUCTS.items()}


def _decimal(value) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return amount if amount > 0 else None


def _when(value) -> datetime | None:
    parsed = parse_datetime(str(value or "")) if value else None
    return parsed if parsed and parsed.year > 1970 else None


#: Least share of 5SIM orders that got a code (its `rate`, in %) for us to sell
#: an operator's numbers. On 6 Dec 2026 we sold UK WhatsApp from an operator at
#: 2.26% and Philippines WhatsApp at 11%; neither customer got a code.
MIN_DELIVERY_RATE = 20.0


def best_operator(operators: dict) -> tuple[str, Decimal, int] | None:
    """(operator, cost, count) of the in-stock operator most likely to deliver.

    Highest `rate` first, then the cheapest. When 5SIM has delivery figures for
    any in-stock operator, one below MIN_DELIVERY_RATE is never chosen - none
    good enough reads as sold out. When it has none (too few orders to measure,
    common for small apps), the cheapest is taken: no evidence either way.
    """
    in_stock = []
    for name, entry in (operators or {}).items():
        if not isinstance(entry, dict):
            continue
        cost = _decimal(entry.get("cost"))
        try:
            count = int(entry.get("count") or 0)
            rate = float(entry.get("rate") or 0)
        except (TypeError, ValueError):
            continue
        if cost is None or count <= 0:
            continue
        in_stock.append((-rate, cost, str(name), count))
    if any(rate for rate, *_ in in_stock):
        in_stock = [entry for entry in in_stock if -entry[0] >= MIN_DELIVERY_RATE]
    if not in_stock:
        return None
    _, cost, name, count = min(in_stock)
    return name, cost, count


class FiveSimProvider(VerificationProvider):
    key = "fivesim"
    display_name = "5SIM"
    permits_code_display = True
    supports_webhooks = False
    supports_balance = True

    BASE_URL = "https://5sim.net"

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        credentials = settings.PROVIDER_CREDENTIALS.get(self.key, {})
        self.api_key = str(self.config.get("api_key") or credentials.get("api_key") or "")
        self.base_url = str(credentials.get("base_url") or self.BASE_URL).rstrip("/")
        self._session = requests.Session()

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    # -- transport -------------------------------------------------------

    def _call(self, path: str, params: dict | None = None, *, keyed: bool = True):
        """JSON on success; a refusal comes back as `{"error": "<5SIM's words>"}`."""
        headers = {"Accept": "application/json"}
        if keyed:
            if not self.is_configured:
                logger.error("provider_not_configured", extra={"operation": path})
                raise ServiceUnavailable("Verification is temporarily unavailable.",
                                         code="PROVIDER_NOT_CONFIGURED")
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            response = self._session.request("GET", f"{self.base_url}{path}", params=params,
                                             headers=headers, timeout=REQUEST_TIMEOUT)
        except requests.Timeout as exc:
            logger.warning("fivesim_timeout", extra={"path": path})
            raise ProviderError("The verification provider did not respond in time.") from exc
        except requests.RequestException as exc:
            logger.warning("fivesim_transport_error", extra={"path": path})
            raise ProviderError("We could not reach the verification provider.") from exc

        if response.status_code in (429, 503):
            logger.warning("fivesim_rate_limited", extra={"path": path,
                                                          "status": response.status_code})
            pacing.note_throttled(self.key)  # background work stands aside
            raise ServiceUnavailable("The verification provider is busy. Please try again shortly.",
                                     code="PROVIDER_RATE_LIMITED")
        if response.status_code in (401, 403):
            logger.error("fivesim_unauthorised", extra={"path": path,
                                                        "status": response.status_code})
            raise ProviderError("The verification provider rejected our credentials.")
        if response.status_code >= 500:
            logger.error("fivesim_http_error", extra={"path": path,
                                                      "status": response.status_code})
            raise ProviderError("The verification provider could not complete that request.")
        try:
            return response.json()
        except ValueError:
            # Refusals ("no free phones", "order not found", ...) are plain text.
            text = str(response.text or "").strip().lower()[:80]
            if response.status_code in (200, 400, 404) and text:
                return {"error": text}
            logger.error("fivesim_unreadable_response", extra={"path": path,
                                                               "status": response.status_code})
            raise ProviderError(
                "The verification provider returned an unreadable response.") from None

    # -- catalogue -------------------------------------------------------

    def _country_list(self) -> dict[str, tuple[str, str]]:
        """Our ISO code -> (5SIM's key, English name): "GB" -> ("england", "England")."""
        cached = cache.get("fivesim:country_list")
        if cached is None:
            payload = self._call("/v1/guest/countries", keyed=False)
            if not isinstance(payload, dict) or "error" in payload:
                raise ProviderError("The verification provider returned an unexpected response.")
            cached = {}
            for key, entry in payload.items():
                for iso in (entry.get("iso") or {}) if isinstance(entry, dict) else ():
                    cached.setdefault(str(iso).upper(),
                                      (str(key), str(entry.get("text_en") or key.title())))
            cache.set("fivesim:country_list", cached, CATALOGUE_CACHE_SECONDS)
        return cached

    def _countries(self) -> dict[str, str]:
        """Our ISO code -> 5SIM's country name ("GH" -> "ghana")."""
        return {iso: key for iso, (key, _) in self._country_list().items()}

    def _country(self, country_code: str) -> str:
        name = self._countries().get(str(country_code).upper())
        if not name:
            raise ProviderError("We do not offer numbers for that country.")
        return name

    def _prices(self, country: str) -> dict:
        """product -> operator -> {cost, count, rate}, for one country."""
        key = f"fivesim:prices:{country}"
        cached = cache.get(key)
        if cached is None:
            payload = self._call("/v1/guest/prices", {"country": country}, keyed=False)
            if not isinstance(payload, dict) or "error" in payload:
                raise ProviderError("The verification provider returned an unexpected response.")
            cached = payload.get(country) or {}
            cache.set(key, cached, PRICES_CACHE_SECONDS)
        return cached

    def _product_prices(self, product: str) -> dict:
        """country -> operator -> {cost, count, rate}, for one product.

        One call answers every country, so a buy screen listing 130 countries
        checks stock with one request, not 130 (5SIM refuses such bursts).
        """
        key = f"fivesim:product:{product}"
        cached = cache.get(key)
        if cached is None:
            payload = self._call("/v1/guest/prices", {"product": product}, keyed=False)
            if not isinstance(payload, dict) or "error" in payload:
                raise ProviderError("The verification provider returned an unexpected response.")
            cached = payload.get(product) or {}
            cache.set(key, cached, PRICES_CACHE_SECONDS)
        return cached

    @staticmethod
    def _product(service_code: str) -> str:
        return PRODUCTS.get(str(service_code).lower(), str(service_code).lower())

    def _pick(self, service_code: str, country_code: str) -> tuple[str, str, Decimal, int] | None:
        country = self._country(country_code)
        choice = best_operator(self._product_prices(self._product(service_code)).get(country))
        return choice and (country, *choice)

    def get_countries(self) -> list[ProviderCountryDTO]:
        """Every 5SIM country: all are synced and priced; MARKETPLACE_COUNTRIES
        decides which the shop shows."""
        return [ProviderCountryDTO(code=iso, name=COUNTRY_NAMES.get(iso, name))
                for iso, (_, name) in self._country_list().items()]

    def get_services(self, *, priority=None, time_budget=None,
                     skip=None) -> list[ProviderServiceDTO]:
        """The best operator's price per service, for services already in our shop.

        5SIM's product names are nearly all our slugs already ("whatsapp",
        "tiktok"; PRODUCTS has the rest), so only matches are offered: its
        500-odd other products never add half-named entries to the shop.
        """
        from apps.catalog.models import Service

        known = set(Service.objects.values_list("slug", flat=True))
        offerings: list[ProviderServiceDTO] = []
        # One call per country (~155, under 5SIM's 100/s): the all-in-one price
        # list is 10 MB, too much to hold in a worker at once.
        failed = 0
        countries = self._countries()
        # 5SIM answers 429 to back-to-back price calls (31 in the 14:15 sync on
        # 6 Dec, after 11 countries): calls are spaced by the shared pacing,
        # which slows down and stands aside on a 429, and a refused country
        # is asked once more after the pause.
        deadline = time.monotonic() + (time_budget or SYNC_TIME_BUDGET_SECONDS)
        for iso, country in countries.items():
            prices = None
            for _ in range(2):
                if not pacing.wait_turn(self.key, deadline):
                    break
                try:
                    prices = self._prices(country)
                    pacing.note_ok(self.key)
                    break
                except ServiceUnavailable:
                    continue  # throttled: wait_turn sits out the pause
                except ProviderError:
                    break
            if prices is None:
                # Its rows stay as they were; the next sync tries again.
                failed += 1
                continue
            for product, operators in prices.items():
                slug = product if product in known else OUR_SLUGS.get(product)
                if slug not in known:
                    continue
                choice = best_operator(operators)
                if choice:
                    _, cost, count = choice
                else:
                    # Sold out everywhere: listed as such, so the shop stops
                    # offering it until stock returns.
                    cost = min((c for c in (_decimal(o.get("cost")) for o in operators.values()
                                            if isinstance(o, dict)) if c), default=None)
                    count = 0
                    if cost is None:
                        continue
                offerings.append(ProviderServiceDTO(
                    code=slug, name=slug, country_code=iso, cost=cost, currency="USD",
                    available=count > 0, available_count=count,
                    ttl_minutes=NUMBER_LIFETIME_MINUTES))
        if countries and failed == len(countries):
            raise ProviderError("The verification provider's price list could not be read.")
        logger.info("fivesim_catalog_listed", extra={"offerings": len(offerings),
                                                     "countries_failed": failed})
        return offerings

    def get_pricing(self, service_code: str, country_code: str) -> Decimal:
        choice = self._pick(service_code, country_code)
        if not choice:
            raise ProviderError("That service has no price available right now.")
        return choice[2]

    availability_is_cached = True

    def get_availability(self, service_code: str, country_code: str) -> AvailabilityDTO:
        try:
            choice = self._pick(service_code, country_code)
        except ProviderError:
            return AvailabilityDTO(available=False, count=0, note="Not offered.")
        return AvailabilityDTO(available=bool(choice), count=choice[3] if choice else 0)

    # -- orders ----------------------------------------------------------

    def _refused(self, reason: str) -> ProviderError:
        if reason in OPERATIONAL_ERRORS:
            logger.error("fivesim_operational_error", extra={"provider_code": reason})
        else:
            logger.warning("fivesim_order_refused", extra={"provider_code": reason})
        out_of_stock = reason == "no free phones"
        error = ProviderError("No number is available for that service right now."
                              if out_of_stock else "Verification is temporarily unavailable.")
        # "Unavailable" is what orders.services reads as out of stock.
        error.provider_code = "Unavailable" if out_of_stock else reason
        error.operational = reason in OPERATIONAL_ERRORS
        return error

    def create_order(self, service_code: str, country_code: str,
                     idempotency_key: str) -> ProviderOrderDTO:
        product = self._product(service_code)
        cache.delete(f"fivesim:product:{product}")  # live stock, not cached
        choice = self._pick(service_code, country_code)
        if not choice:
            raise self._refused("no free phones")
        country, operator, _, _ = choice
        payload = self._call(f"/v1/user/buy/activation/{country}/{operator}/{product}")
        if not isinstance(payload, dict) or "error" in payload or not payload.get("id"):
            reason = str(payload.get("error") or "") if isinstance(payload, dict) else ""
            raise self._refused(reason)
        order = self._order(payload)
        logger.info("fivesim_order_created", extra={"order": order.provider_order_id,
                                                    "operator": operator})
        return order

    def _order(self, payload: dict) -> ProviderOrderDTO:
        order_id = str(payload.get("id"))
        status = str(payload.get("status") or "").upper()
        expires_at = _when(payload.get("expires"))
        messages = [m for m in (payload.get("sms") or []) if isinstance(m, dict)
                    and (m.get("code") or m.get("text"))]
        latest = messages[-1] if messages else None

        if latest:
            state = ProviderOrderState.CODE_RECEIVED  # a message is the proof
        elif status in ("CANCELED", "BANNED"):
            state = ProviderOrderState.CANCELLED
        elif status in ("TIMEOUT", "FINISHED") or (expires_at and timezone.now() > expires_at):
            state = ProviderOrderState.EXPIRED
        else:
            if status not in ("PENDING", "RECEIVED"):
                logger.warning("fivesim_unknown_status", extra={"status": status[:20]})
            state = ProviderOrderState.WAITING_FOR_CODE

        code = None
        if latest:
            text = str(latest.get("text") or "")
            code = CodeDTO(code=str(latest.get("code") or text).strip(), full_text=text,
                           received_at=_when(latest.get("date") or latest.get("created_at")),
                           sender=str(latest.get("sender") or ""))
        phone = str(payload.get("phone") or "")
        received = code.received_at if code else None
        return ProviderOrderDTO(
            provider_order_id=order_id, state=state, phone_number=phone,
            expires_at=expires_at, cost=_decimal(payload.get("price")), currency="USD",
            code=code,
            reusable_until=(received or timezone.now()) + REUSE_WINDOW if code else None,
            failure_reason=("The provider cancelled this number."
                            if state == ProviderOrderState.CANCELLED else ""),
            raw={"status": status[:20], "operator": str(payload.get("operator") or "")[:40],
                 "product": str(payload.get("product") or "")[:40]})

    def get_order_status(self, provider_order_id: str) -> ProviderOrderDTO:
        payload = self._call(f"/v1/user/check/{provider_order_id}")
        if not isinstance(payload, dict) or "error" in payload:
            raise ProviderError("The verification provider could not find that order.")
        return self._order(payload)

    def get_verification_code(self, provider_order_id: str) -> CodeDTO | None:
        return self.get_order_status(provider_order_id).code

    def cancel_order(self, provider_order_id: str) -> bool:
        """5SIM refunds a cancelled order; it refuses one that already has a code."""
        payload = self._call(f"/v1/user/cancel/{provider_order_id}")
        ok = isinstance(payload, dict) and str(payload.get("status") or "").upper() == "CANCELED"
        logger.info("fivesim_cancel", extra={"order": provider_order_id, "accepted": ok})
        return ok

    def refund_order(self, provider_order_id: str) -> bool:
        return self.cancel_order(provider_order_id)

    # -- the same number again, and bad numbers ----------------------------

    supports_reuse = True

    def reuse_order(self, provider_order_id: str, idempotency_key: str) -> ProviderOrderDTO:
        """Re-buy: the original order says which product and number to ask for."""
        original = self.get_order_status(provider_order_id)
        number = "".join(ch for ch in original.phone_number if ch.isdigit())
        product = original.raw.get("product")
        if not (number and product):
            raise self._refused("reuse not possible")
        payload = self._call(f"/v1/user/reuse/{product}/{number}")
        if not isinstance(payload, dict) or "error" in payload or not payload.get("id"):
            raise self._refused(str(payload.get("error") or "") if isinstance(payload, dict)
                                else "")
        return self._order(payload)

    supports_issue_reports = True
    #: Customer reports go to 5SIM the moment they are filed: a ban is only
    #: taken while the order is still open (15 minutes), long before staff review.
    reports_straight_away = True
    has_open_order_ceiling = False

    def report_number_issue(self, provider_order_id: str, reason: str) -> bool | None:
        """Ban: tells 5SIM the number did not work. Refused once the order has closed."""
        payload = self._call(f"/v1/user/ban/{provider_order_id}")
        ok = isinstance(payload, dict) and str(payload.get("status") or "").upper() == "BANNED"
        logger.info("fivesim_ban", extra={"order": provider_order_id, "accepted": ok})
        return ok

    # -- our account -----------------------------------------------------

    def get_balance(self) -> BalanceDTO:
        payload = self._call("/v1/user/profile")
        try:
            return BalanceDTO(available=Decimal(str(payload["balance"])),
                              frozen=Decimal(str(payload.get("frozen_balance") or 0)),
                              currency="USD")
        except (KeyError, InvalidOperation, TypeError, ValueError) as exc:
            raise ProviderError("The verification provider did not report a balance.") from exc

    def account_balance(self) -> Decimal | None:
        try:
            return self.get_balance().available
        except (ProviderError, ServiceUnavailable):
            return None

    def health_check(self) -> bool:
        return self.is_configured and self.account_balance() is not None

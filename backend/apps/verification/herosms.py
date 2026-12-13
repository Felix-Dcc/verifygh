"""HeroSMS adapter: one-time activation numbers from many countries.

Built 9 Dec 2026. HeroSMS took over SMS-Activate's business and kept its API
(the "handler_api" protocol). Its own docs page only renders in a browser,
which we could not open, so this follows the SMS-Activate protocol as widely
published. Checked live on 9 Dec 2026: key, USD balance, country ids and
service codes all as below.

    GET /stubs/handler_api.php?api_key=KEY&action=...
      getBalance                       ACCESS_BALANCE:12.34
      getCountries                     {"187": {"id": 187, "eng": "USA", ...}}
      getServicesList                  {"status": "success",
                                        "services": [{"code": "wa", "name": ...}]}
      getPrices&country=N              {"N": {"wa": {"cost": 0.5, "count": 120}}}
      getPrices&service=wa             {"N": {"wa": {"cost": .., "count": ..}}, ...}
      getNumberV2&service&country      {"activationId", "phoneNumber",
              [&maxPrice]               "activationCost", "activationEndTime", ...}
                                       or NO_NUMBERS / NO_BALANCE / BAD_KEY / ...
      getStatus&id=N                   STATUS_WAIT_CODE | STATUS_WAIT_RETRY:code |
                                       STATUS_WAIT_RESEND | STATUS_OK:code |
                                       STATUS_CANCEL
      setStatus&id=N&status=8          ACCESS_CANCEL (refunded); EARLY_CANCEL_DENIED
                                       in the first two minutes

The API key travels in the URL (the protocol has no header), so a URL is never
logged here.

**Prices** are read as HEROSMS_CURRENCY (USD by default). SMS-Activate once
priced in roubles: check the balance currency in the hand-test.

**Countries** come as numbers with English names; they are matched to the
countries already in our shop by name (ALIASES for the odd ones). A country we
cannot match is skipped, never guessed.

**AUTHORISATION.** HeroSMS's resale terms are unread. Staff record written
permission in Admin > Providers (`resale_authorized`) before anything is sold
through it. Without HEROSMS_API_KEY it is not even synced.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal, InvalidOperation

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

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

logger = logging.getLogger("verifygh.provider.herosms")

REQUEST_TIMEOUT = 20
CATALOGUE_CACHE_SECONDS = 6 * 3600
PRICES_CACHE_SECONDS = 60
#: The whole price list (every service and country, ~5 MB) in one request.
OFFERS_TIMEOUT = 60
#: We buy at the cheapest price tier holding at least this many numbers.
#: HeroSMS's listed "default" price often has none left (UK Telegram: $0.35
#: listed, 0 numbers; cheapest real $0.3868), and a purchase capped at it is
#: refused (10 Dec 2026).
MIN_TIER_STOCK = 20
#: SMS-Activate numbers wait 20 minutes for a code. Used only when the order
#: itself does not say (activationEndTime).
NUMBER_LIFETIME_MINUTES = 20

#: Refusals that are ours to fix, not the customer's bad luck.
OPERATIONAL_ERRORS = {"NO_BALANCE", "BAD_KEY", "BANNED", "ACCOUNT_INACTIVE"}

#: SMS-Activate service codes -> our slugs, for the services customers buy
#: most. Anything else is matched by name (see _service_map).
SERVICES = {
    "wa": "whatsapp", "tg": "telegram", "go": "google", "fb": "facebook",
    "ig": "instagram", "lf": "tiktok", "ds": "discord", "tw": "twitter",
    "vi": "viber", "wb": "wechat", "oi": "tinder", "ts": "paypal",
    "am": "amazon", "mm": "microsoft", "fu": "snapchat", "ub": "uber",
    # Same service, another name at HeroSMS (checked against our shop, 9 Dec).
    "pf": "plentyoffish", "vk": "vk", "me": "line", "ayz": "kimiai", "agk": "i-say",
    "aaz": "ozansuperapp", "bwd": "fetchrewards", "hw": "alipay", "cq": "mercadolibre",
}

#: HeroSMS codes never offered: "Full rent" is a rental, not a one-time code.
SKIPPED = {"full"}

#: HeroSMS English name (normalised) -> ISO code, where it is not our name.
ALIASES = {
    "usa": "US", "unitedstates": "US", "england": "GB", "unitedkingdom": "GB",
    "uk": "GB", "ivorycoast": "CI", "cotedivoire": "CI", "drcongo": "CD",
    "congodemrepublic": "CD", "czech": "CZ", "czechrepublic": "CZ",
    "southkorea": "KR", "korea": "KR", "russia": "RU", "vietnam": "VN",
    "laos": "LA", "moldova": "MD", "macedonia": "MK", "northmacedonia": "MK",
    "bosniaandherzegovina": "BA", "bosnia": "BA", "uae": "AE",
    "unitedarabemirates": "AE", "hongkong": "HK", "taiwan": "TW",
}

#: HeroSMS countries not yet in our shop (9 Dec 2026): normalised name ->
#: (ISO code, the name we show). Left out on purpose: sanctioned or high-risk
#: markets (Iran, Syria, Cuba, Sudan, South Sudan, Yemen, Libya, Somalia,
#: Eritrea, Iraq, Belarus).
NEW_COUNTRIES = {
    "ukraine": ("UA", "Ukraine"), "china": ("CN", "China"), "myanmar": ("MM", "Myanmar"),
    "macao": ("MO", "Macao"), "turkey": ("TR", "Turkey"),
    "newzealand": ("NZ", "New Zealand"), "mali": ("ML", "Mali"),
    "papua": ("PG", "Papua New Guinea"), "timorleste": ("TL", "Timor-Leste"),
    "zimbabwe": ("ZW", "Zimbabwe"), "salvador": ("SV", "El Salvador"),
    "swaziland": ("SZ", "Eswatini"), "qatar": ("QA", "Qatar"), "brunei": ("BN", "Brunei"),
    "centralafricanrepublic": ("CF", "Central African Republic"),
    "dominica": ("DM", "Dominica"), "grenada": ("GD", "Grenada"),
    "iceland": ("IS", "Iceland"), "niger": ("NE", "Niger"), "monaco": ("MC", "Monaco"),
    "lebanon": ("LB", "Lebanon"), "frenchguiana": ("GF", "French Guiana"),
    "caymanislands": ("KY", "Cayman Islands"), "switzerland": ("CH", "Switzerland"),
    "saotomeandprincipe": ("ST", "Sao Tome and Principe"),
    "montserrat": ("MS", "Montserrat"), "anguilla": ("AI", "Anguilla"),
    "japan": ("JP", "Japan"), "palestine": ("PS", "Palestine"), "fiji": ("FJ", "Fiji"),
    "singapore": ("SG", "Singapore"), "malta": ("MT", "Malta"),
    "liechtenstein": ("LI", "Liechtenstein"), "gibraltar": ("GI", "Gibraltar"),
    "kosovo": ("XK", "Kosovo"), "niue": ("NU", "Niue"),
}
#: Never sold from HeroSMS. Canada: almost no real SIMs (WhatsApp 2 of 91,950,
#: Facebook 14 of 202,075) and no codes arrived; owner's call, 10 Dec 2026.
NOT_SOLD = {"CA"}
#: The only services sold from HeroSMS: the shop's top three, where its numbers
#: did deliver (owner, 13 Dec 2026, after a pause for no codes on the rest).
SOLD_SERVICES = {"whatsapp", "telegram", "facebook"}

NEW_COUNTRY_NAMES = {**dict(NEW_COUNTRIES.values()),
                     # Reached through ALIASES, so they need a name of their own too.
                     "AE": "United Arab Emirates", "CD": "DR Congo", "CI": "Ivory Coast",
                     "KR": "South Korea", "CZ": "Czech Republic", "MK": "North Macedonia",
                     "BA": "Bosnia and Herzegovina", "HK": "Hong Kong", "TW": "Taiwan",
                     "VN": "Vietnam", "LA": "Laos", "MD": "Moldova", "RU": "Russia",
                     "US": "United States", "GB": "United Kingdom"}


def _norm(name: str) -> str:
    return re.sub(r"[^a-z]", "", str(name or "").lower())


def _decimal(value) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return amount if amount > 0 else None


def _count(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _tier(offer: dict) -> tuple[Decimal | None, int]:
    """(price we can really buy at, numbers in stock) from one offer's tiers.

    `map` is price -> numbers at or under that price (cumulative).
    """
    counts = offer.get("counts") or {}
    tiers = sorted((price, _count(n)) for p, n in (offer.get("map") or {}).items()
                   if (price := _decimal(p)) is not None)
    if not tiers:
        return (_decimal((offer.get("prices") or {}).get("default")),
                _count(counts.get("defaultPrice")))
    for price, cumulative in tiers:
        if cumulative >= MIN_TIER_STOCK:
            return price, cumulative
    return tiers[-1] if tiers[-1][1] > 0 else (tiers[0][0], 0)  # listed, sold out


def _when(value) -> datetime | None:
    """"2026-12-09 10:20:00" (Moscow time in SMS-Activate's API) -> aware UTC."""
    try:
        naive = datetime.strptime(str(value or "")[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return naive.replace(tzinfo=dt_timezone(timedelta(hours=3))).astimezone(UTC)


class HeroSmsProvider(VerificationProvider):
    key = "herosms"
    display_name = "HeroSMS"
    permits_code_display = True
    supports_webhooks = False
    supports_balance = True
    availability_is_cached = True

    BASE_URL = "https://hero-sms.com/stubs/handler_api.php"

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        credentials = settings.PROVIDER_CREDENTIALS.get(self.key, {})
        self.api_key = str(self.config.get("api_key") or credentials.get("api_key") or "")
        self.base_url = str(credentials.get("base_url") or self.BASE_URL)
        self.offers_url = self.base_url.split("/stubs/")[0] + "/api/v1/activations/offers/sms"
        self.currency = str(credentials.get("currency") or "USD").upper()
        self._session = requests.Session()

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    # -- transport -------------------------------------------------------

    def _call(self, action: str, **params):
        """Parsed JSON, or HeroSMS's plain-text answer ("NO_NUMBERS", ...)."""
        if not self.is_configured:
            logger.error("provider_not_configured", extra={"operation": action})
            raise ServiceUnavailable("Verification is temporarily unavailable.",
                                     code="PROVIDER_NOT_CONFIGURED")
        query = {"api_key": self.api_key, "action": action, **params}
        try:
            response = self._session.request("GET", self.base_url, params=query,
                                             timeout=REQUEST_TIMEOUT)
        except requests.Timeout:
            logger.warning("herosms_timeout", extra={"operation": action})
            # `from None`: the exception text holds the URL, and so the key.
            raise ProviderError("The verification provider did not respond in time.") from None
        except requests.RequestException:
            logger.warning("herosms_transport_error", extra={"operation": action})
            raise ProviderError("We could not reach the verification provider.") from None

        if response.status_code in (429, 503):
            logger.warning("herosms_rate_limited", extra={"operation": action})
            pacing.note_throttled(self.key)
            raise ServiceUnavailable("The verification provider is busy. Please try again shortly.",
                                     code="PROVIDER_RATE_LIMITED")
        if response.status_code >= 400:
            # The legacy API answers refusals (NO_NUMBERS, EARLY_CANCEL_DENIED) as
            # {"title": ...} with a 4xx: pass them on like its plain-text codes.
            try:
                title = str(response.json().get("title") or "")[:40]
            except (ValueError, AttributeError):
                title = ""
            if title and title not in ("BAD_KEY", "BAD_API_KEY"):
                return title
            logger.error("herosms_http_error", extra={"operation": action,
                                                      "status": response.status_code})
            raise ProviderError("The verification provider could not complete that request.")
        try:
            return response.json()
        except ValueError:
            text = str(response.text or "").strip()[:200]
            if text == "BAD_KEY":
                logger.error("herosms_unauthorised", extra={"operation": action})
                raise ProviderError("The verification provider rejected our credentials.") \
                    from None
            return text

    def _json(self, action: str, **params) -> dict:
        payload = self._call(action, **params)
        if not isinstance(payload, dict):
            logger.warning("herosms_unexpected_answer",
                           extra={"operation": action, "provider_code": str(payload)[:40]})
            raise ProviderError("The verification provider returned an unexpected response.")
        return payload

    # -- catalogue -------------------------------------------------------

    def _country_ids(self) -> dict[str, str]:
        """Our ISO code -> HeroSMS country id, for countries we can name."""
        cached = cache.get("herosms:countries")
        if cached is None:
            from apps.catalog.models import Country

            ours = {_norm(name): code for code, name in
                    Country.objects.values_list("code", "name")}
            cached = {}
            unmatched = 0
            for entry in self._json("getCountries").values():
                if not isinstance(entry, dict) or str(entry.get("visible", 1)) == "0":
                    continue
                name = _norm(entry.get("eng"))
                if "virtual" in name:
                    continue  # "USA (virtual)" beside the real "USA"
                iso = (ALIASES.get(name) or ours.get(name)
                       or NEW_COUNTRIES.get(name, (None,))[0])
                if iso and iso not in NOT_SOLD:
                    cached.setdefault(iso, str(entry.get("id")))
                elif iso:
                    continue
                else:
                    unmatched += 1
            logger.info("herosms_countries", extra={"matched": len(cached),
                                                    "unmatched": unmatched})
            cache.set("herosms:countries", cached, CATALOGUE_CACHE_SECONDS)
        return cached

    def _country(self, country_code: str) -> str:
        country = self._country_ids().get(str(country_code).upper())
        if not country:
            raise ProviderError("We do not offer numbers for that country.")
        return country

    def _service_map(self) -> dict[str, str]:
        """HeroSMS service code -> our slug, for every HeroSMS service.

        A service we already sell keeps its slug (by SERVICES, then by name);
        any other is added to the shop under its HeroSMS name (owner's choice,
        9 Dec 2026). SKIPPED services are never offered.
        """
        return {code: slug for code, (slug, _) in self._services().items()}

    def _services(self) -> dict[str, tuple[str, str]]:
        """HeroSMS service code -> (our slug, the name to show for a new service)."""
        cached = cache.get("herosms:services")
        if cached is None:
            from django.utils.text import slugify

            from apps.catalog.models import Service

            slugs = dict(Service.objects.values_list("slug", "name"))
            by_name = {_norm(name): slug for slug, name in slugs.items()}
            by_name.update({_norm(slug): slug for slug in slugs})
            cached, taken = {}, set()
            for entry in self._json("getServicesList").get("services") or []:
                if not isinstance(entry, dict):
                    continue
                code = str(entry.get("code") or "").strip()
                name = " ".join(str(entry.get("name") or "").split())[:80]
                if not code or code in SKIPPED or not name:
                    continue
                slug = SERVICES.get(code) or by_name.get(_norm(name))
                if slug not in slugs:
                    slug = slugify(name)[:50] or f"herosms-{code}"
                    if slug in taken:  # two HeroSMS services with one name
                        slug = f"{slug}-{code}"[:64]
                taken.add(slug)
                cached[code] = (slug, slugs.get(slug, name))
            for code, slug in SERVICES.items():
                if slug in slugs:
                    cached.setdefault(code, (slug, slugs[slug]))
            cache.set("herosms:services", cached, CATALOGUE_CACHE_SECONDS)
        return cached

    def _code_for(self, service_code: str) -> str:
        slug = str(service_code).lower()
        for code, ours in self._service_map().items():
            if ours == slug:
                return code
        raise ProviderError("We do not offer that service from this provider.")

    def _offers(self, **params) -> dict[str, dict[str, tuple[Decimal | None, int]]]:
        """service code -> country id -> (cost, count), from HeroSMS's price tiers."""
        if not self.is_configured:
            raise ServiceUnavailable("Verification is temporarily unavailable.",
                                     code="PROVIDER_NOT_CONFIGURED")
        try:
            response = self._session.request(
                "GET", self.offers_url, params=params, timeout=OFFERS_TIMEOUT,
                headers={"Authorization": f"ApiKey {self.api_key}"})
        except requests.RequestException:
            logger.warning("herosms_transport_error", extra={"operation": "offers"})
            raise ProviderError("We could not reach the verification provider.") from None
        if response.status_code in (429, 503):
            pacing.note_throttled(self.key)
            raise ServiceUnavailable("The verification provider is busy. Please try again shortly.",
                                     code="PROVIDER_RATE_LIMITED")
        try:
            data = response.json().get("data") if response.status_code < 400 else None
        except (ValueError, AttributeError):
            data = None
        if not isinstance(data, dict):
            logger.error("herosms_http_error", extra={"operation": "offers",
                                                      "status": response.status_code})
            raise ProviderError("The verification provider's price list could not be read.")
        return {str(code): {str(country): _tier(offer) for country, offer in per_country.items()
                            if isinstance(offer, dict)}
                for code, per_country in data.items() if isinstance(per_country, dict)}

    def _service_prices(self, code: str) -> dict[str, tuple[Decimal | None, int]]:
        """country id -> (cost, count) for one service: one call for every country."""
        key = f"herosms:service:{code}"
        cached = cache.get(key)
        if cached is None:
            cached = self._offers(services=code).get(code, {})
            cache.set(key, cached, PRICES_CACHE_SECONDS)
        return cached

    def _pick(self, service_code: str, country_code: str) -> tuple[str, str, Decimal, int] | None:
        """(service code, country id, cost, count), or None when sold out."""
        code = self._code_for(service_code)
        country = self._country(country_code)
        cost, count = self._service_prices(code).get(country, (None, 0))
        return (code, country, cost, count) if cost and count > 0 else None

    def get_countries(self) -> list[ProviderCountryDTO]:
        from apps.catalog.models import Country

        names = dict(Country.objects.values_list("code", "name"))
        return [ProviderCountryDTO(code=iso,
                                   name=names.get(iso) or NEW_COUNTRY_NAMES.get(iso, iso))
                for iso in self._country_ids()]

    def get_services(self, *, priority=None, time_budget=None,
                     skip=None) -> list[ProviderServiceDTO]:
        """Every matched service and country, from one price-list request."""
        services = self._services()
        country_iso = {country: iso for iso, country in self._country_ids().items()}
        offerings: list[ProviderServiceDTO] = []
        for code, per_country in self._offers().items():
            slug, name = services.get(code, (None, ""))
            if slug not in SOLD_SERVICES:
                continue
            for country, (cost, count) in per_country.items():
                iso = country_iso.get(country)
                if not iso or cost is None:
                    continue
                offerings.append(ProviderServiceDTO(
                    code=slug, name=name, country_code=iso, cost=cost, currency=self.currency,
                    available=count > 0, available_count=count,
                    ttl_minutes=NUMBER_LIFETIME_MINUTES))
        logger.info("herosms_catalog_listed", extra={"offerings": len(offerings)})
        return offerings

    def get_pricing(self, service_code: str, country_code: str) -> Decimal:
        choice = self._pick(service_code, country_code)
        if not choice:
            raise ProviderError("That service has no price available right now.")
        return choice[2]

    def get_availability(self, service_code: str, country_code: str) -> AvailabilityDTO:
        try:
            choice = self._pick(service_code, country_code)
        except ProviderError:
            return AvailabilityDTO(available=False, count=0, note="Not offered.")
        return AvailabilityDTO(available=bool(choice), count=choice[3] if choice else 0)

    # -- orders ----------------------------------------------------------

    def _refused(self, answer: str) -> ProviderError:
        reason = str(answer or "").split(":", 1)[0].strip().upper()[:40]
        operational = reason in OPERATIONAL_ERRORS
        (logger.error if operational else logger.warning)(
            "herosms_order_refused", extra={"provider_code": reason})
        out_of_stock = reason in ("NO_NUMBERS", "WRONG_MAX_PRICE")
        error = ProviderError("No number is available for that service right now."
                              if out_of_stock else "Verification is temporarily unavailable.")
        error.provider_code = "Unavailable" if out_of_stock else reason
        error.operational = operational
        return error

    def create_order(self, service_code: str, country_code: str,
                     idempotency_key: str) -> ProviderOrderDTO:
        code = self._code_for(service_code)
        cache.delete(f"herosms:service:{code}")  # live stock and price
        choice = self._pick(service_code, country_code)
        if not choice:
            raise self._refused("NO_NUMBERS")
        _, country, cost, _ = choice
        # maxPrice: never pay more than the price the customer was quoted on.
        payload = self._call("getNumberV2", service=code, country=country, maxPrice=str(cost))
        if not isinstance(payload, dict) or not payload.get("activationId"):
            raise self._refused(payload if isinstance(payload, str) else "")
        order_id = str(payload["activationId"])
        phone = str(payload.get("phoneNumber") or "")
        expires_at = (_when(payload.get("activationEndTime"))
                      or timezone.now() + timedelta(minutes=NUMBER_LIFETIME_MINUTES))
        # getStatus returns neither: kept for the life of the number.
        cache.set(f"herosms:order:{order_id}", {"phone": phone, "expires": expires_at},
                  3 * 3600)
        logger.info("herosms_order_created", extra={"order": order_id})
        return ProviderOrderDTO(
            provider_order_id=order_id, state=ProviderOrderState.WAITING_FOR_CODE,
            phone_number=f"+{phone.lstrip('+')}" if phone else "", expires_at=expires_at,
            cost=_decimal(payload.get("activationCost")) or cost, currency=self.currency,
            raw={"service": code, "country": country,
                 "operator": str(payload.get("activationOperator") or "")[:40]})

    def get_order_status(self, provider_order_id: str) -> ProviderOrderDTO:
        answer = self._call("getStatus", id=provider_order_id)
        if not isinstance(answer, str):
            raise ProviderError("The verification provider returned an unexpected response.")
        remembered = cache.get(f"herosms:order:{provider_order_id}") or {}
        expires_at = remembered.get("expires")
        phone = remembered.get("phone") or ""
        status, _, value = answer.partition(":")
        code = None
        if status in ("STATUS_OK", "STATUS_WAIT_RETRY") and value.strip():
            code = CodeDTO(code=value.strip(), full_text=value.strip(),
                           received_at=timezone.now())
            state = ProviderOrderState.CODE_RECEIVED
        elif status == "STATUS_CANCEL":
            state = ProviderOrderState.CANCELLED
        elif status in ("STATUS_WAIT_CODE", "STATUS_WAIT_RESEND"):
            state = (ProviderOrderState.EXPIRED if expires_at and timezone.now() > expires_at
                     else ProviderOrderState.WAITING_FOR_CODE)
        else:
            logger.warning("herosms_unknown_status", extra={"status": status[:30]})
            raise ProviderError("The verification provider could not find that order.")
        return ProviderOrderDTO(
            provider_order_id=provider_order_id, state=state,
            phone_number=f"+{phone.lstrip('+')}" if phone else "", expires_at=expires_at,
            currency=self.currency, code=code,
            failure_reason=("The provider cancelled this number."
                            if state == ProviderOrderState.CANCELLED else ""),
            raw={"status": status[:30]})

    def get_verification_code(self, provider_order_id: str) -> CodeDTO | None:
        return self.get_order_status(provider_order_id).code

    def cancel_order(self, provider_order_id: str) -> bool:
        """Status 8 cancels and refunds; refused in the first two minutes or after a code."""
        answer = self._call("setStatus", id=provider_order_id, status=8)
        ok = answer == "ACCESS_CANCEL"
        logger.info("herosms_cancel", extra={"order": provider_order_id, "accepted": ok,
                                             "provider_code": str(answer)[:30]})
        return ok

    def refund_order(self, provider_order_id: str) -> bool:
        return self.cancel_order(provider_order_id)

    # -- our account -----------------------------------------------------

    def get_balance(self) -> BalanceDTO:
        answer = self._call("getBalance")
        status, _, amount = str(answer).partition(":")
        try:
            if status != "ACCESS_BALANCE":
                raise ValueError(status)
            return BalanceDTO(available=Decimal(amount.strip()), currency=self.currency)
        except (InvalidOperation, ValueError) as exc:
            raise ProviderError("The verification provider did not report a balance.") from exc

    def account_balance(self) -> Decimal | None:
        try:
            return self.get_balance().available
        except (ProviderError, ServiceUnavailable):
            return None

    def health_check(self) -> bool:
        return self.is_configured and self.account_balance() is not None

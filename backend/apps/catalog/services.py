"""Catalog synchronisation.

The catalog is *derived* from the provider, never typed in. A sync pulls the
provider's services, countries, costs and availability and upserts them. Our own
`is_enabled` flags are never overwritten by a sync - if an admin disabled a
service, a provider refresh must not silently re-enable it.

Presentation metadata (category, accent colour) is ours, because providers do
not supply it. Note what is deliberately absent: brand logo files. We render a
lettermark in the service's accent colour rather than redistributing third-party
trademarks.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from apps.catalog.models import Country, Provider, ProviderService, Service, ServiceCategory
from apps.verification.registry import get_provider

logger = logging.getLogger("verifygh.catalog")

#: Presentation-only metadata: (category, accent colour).
SERVICE_METADATA: dict[str, tuple[str, str]] = {
    "instagram": (ServiceCategory.SOCIAL, "#C13584"),
    "facebook": (ServiceCategory.SOCIAL, "#1877F2"),
    "tiktok": (ServiceCategory.SOCIAL, "#111111"),
    "x": (ServiceCategory.SOCIAL, "#14171A"),
    "twitter": (ServiceCategory.SOCIAL, "#14171A"),
    "linkedin": (ServiceCategory.BUSINESS, "#0A66C2"),
    "whatsapp": (ServiceCategory.MESSAGING, "#25D366"),
    "telegram": (ServiceCategory.MESSAGING, "#229ED9"),
    "signal": (ServiceCategory.MESSAGING, "#3A76F0"),
    "discord": (ServiceCategory.MESSAGING, "#5865F2"),
    "google": (ServiceCategory.EMAIL, "#4285F4"),
    "github": (ServiceCategory.DEVELOPER, "#24292F"),
    "openai": (ServiceCategory.DEVELOPER, "#10A37F"),
    "amazon": (ServiceCategory.BUSINESS, "#FF9900"),
    "uber": (ServiceCategory.BUSINESS, "#0E0E0E"),
    "airbnb": (ServiceCategory.BUSINESS, "#FF5A5F"),
    "paypal": (ServiceCategory.FINANCE, "#003087"),
}

COUNTRY_FLAGS = {
    "US": "\U0001F1FA\U0001F1F8",
    "GB": "\U0001F1EC\U0001F1E7",
    "CA": "\U0001F1E8\U0001F1E6",
    "NL": "\U0001F1F3\U0001F1F1",
    "DE": "\U0001F1E9\U0001F1EA",
    "FR": "\U0001F1EB\U0001F1F7",
    "ES": "\U0001F1EA\U0001F1F8",
    "GH": "\U0001F1EC\U0001F1ED",
    "NG": "\U0001F1F3\U0001F1EC",
    "KE": "\U0001F1F0\U0001F1EA",
    "ZA": "\U0001F1FF\U0001F1E6",
}


def marketplace_readiness() -> dict:
    """Can the marketplace actually sell anything right now?

    Four things have to be true together, and each fails differently: a provider
    must be configured, an exchange rate must exist to price in cedis, at least
    one offering must be purchasable, and that offering must actually price.

    The last one was learned the hard way. Counting purchasable rows said the
    marketplace was open while every single purchase raised NoPricingRule,
    because no pricing rule existed - so deposits were accepted into a shop
    where nothing could be bought. An offering nobody can be quoted a price for
    is not stock, and readiness has to mean "a customer can complete a
    purchase", not "rows exist".

    Deliberately one function rather than a query repeated wherever the question
    comes up. The landing page, the deposit guard and the admin health panel all
    need the same answer, and three copies of it would drift until they
    disagreed - at which point we would be taking money on one screen while
    another said the shop was shut.
    """
    from apps.pricing.rates import latest_rate_row
    from apps.verification.registry import get_default_provider_row

    provider_row = get_default_provider_row()
    rate = latest_rate_row()
    purchasable = ProviderService.objects.filter(
        is_enabled=True,
        is_available=True,
        provider__is_enabled=True,
        service__is_enabled=True,
        country__is_enabled=True,
    ).count()

    # Prove it by pricing one, rather than trusting that a rule exists and
    # covers this offering: rules are scoped by service and country, so a rule
    # that matches nothing is the same as no rule at all.
    priceable = False
    if purchasable and rate is not None:
        priceable = _cheapest_offering_prices()

    return {
        "ready": bool(provider_row and rate and purchasable and priceable),
        "provider_configured": provider_row is not None,
        "exchange_rate_configured": rate is not None,
        "purchasable_offerings": purchasable,
        "pricing_configured": priceable,
    }


def _cheapest_offering_prices() -> bool:
    """Can we actually quote a customer for something?

    One offering, not all of them: this runs on the deposit screen and the
    landing page, and pricing sixty rows to answer "are we open" would be
    wasteful. If the cheapest prices, a pricing rule exists and matches.
    """
    from apps.pricing.engine import NoPricingRule, quote_for_offering

    offering = (
        ProviderService.objects.filter(
            is_enabled=True,
            is_available=True,
            provider__is_enabled=True,
            service__is_enabled=True,
            country__is_enabled=True,
        )
        .select_related("service", "country", "provider")
        .order_by("cost_amount")
        .first()
    )
    if offering is None:
        return False

    try:
        quote_for_offering(offering)
    except NoPricingRule:
        logger.warning("no_pricing_rule_matches_catalogue")
        return False
    except Exception:
        # Any other pricing failure is still a customer who cannot buy.
        logger.exception("pricing_check_failed")
        return False
    return True


def _cost_change(offering, previous, dto, selling: set):
    """What the provider now charges, unsaved. Only markets we sell are kept:
    the full provider catalogue changes constantly and nobody buys most of it."""
    from apps.pricing.models import CostSource, ProviderCostChange

    if offering.country.code not in selling:
        return None
    return ProviderCostChange(
        offering=offering,
        provider_key=offering.provider.adapter_key,
        service_name=offering.service.name[:80],
        country_code=offering.country.code,
        old_cost=previous[0] if previous else None,
        new_cost=dto.cost,
        currency=dto.currency,
        source=CostSource.PROVIDER_API,
        sync_method="CATALOG_SYNC",
    )


def ensure_provider_row(adapter_key: str) -> Provider:
    # A new real provider starts unauthorised: it can be synced and priced, but
    # nothing is sold through it until staff record its written permission.
    # The development mock needs none, and production refuses to run it.
    # A supplier other than the primary starts behind it (priority 200, as 5SIM
    # was set by hand in migration 0015): a cheaper newcomer must never take
    # over the primary's countries by price alone. Staff can change it.
    primary = adapter_key == settings.VERIFYGH["VERIFICATION_PROVIDER"]
    provider, created = Provider.objects.get_or_create(
        adapter_key=adapter_key,
        defaults={"name": adapter_key.title(), "is_enabled": True,
                  "resale_authorized": adapter_key == "mock",
                  "priority": 100 if primary else 200},
    )
    if created:
        logger.info("provider_row_created", extra={"adapter_key": adapter_key})
    return provider


def priority_service_codes() -> list[str]:
    """Services to price first when a provider prices one call at a time.

    Staff-marked popular services, then what customers pinned, then what they
    bought in the last 30 days - the services a customer is actually likely
    to look for.
    """
    from datetime import timedelta

    from django.db.models import Count

    from apps.catalog.models import PinnedService
    from apps.orders.models import Order

    codes: list[str] = list(
        Service.objects.filter(is_popular=True).order_by("popular_rank", "name")
        .values_list("slug", flat=True)
    )
    codes += list(
        PinnedService.objects.values("service__slug").annotate(n=Count("id"))
        .order_by("-n").values_list("service__slug", flat=True)[:50]
    )
    codes += list(
        Order.objects.filter(created_at__gte=timezone.now() - timedelta(days=30))
        .values("service__slug").annotate(n=Count("id")).order_by("-n")
        .values_list("service__slug", flat=True)[:50]
    )
    seen: set[str] = set()
    return [code for code in codes if not (code in seen or seen.add(code))]


def sync_catalog(adapter_key: str | None = None, *, time_budget: float | None = None) -> dict:
    """Pull the provider catalogue and upsert it.

    Returns a summary so the admin UI and the Celery log can both show what
    changed.
    """
    provider_client = get_provider(adapter_key)
    provider_row = ensure_provider_row(provider_client.key)

    summary = {
        "provider": provider_client.key,
        "countries": 0,
        "services": 0,
        "offerings": 0,
        "unavailable": 0,
        "errors": [],
    }

    if not provider_row.is_enabled:
        # A switched-off provider is not called at all - not even to read its
        # catalogue. Its existing rows and every order made through it stay.
        logger.info("catalog_sync_skipped_disabled", extra={"provider": provider_client.key})
        summary["errors"].append(f"{provider_row.name} is disabled; nothing was synced.")
        return summary

    # Prices fetched within the window still stand: no call is spent on them.
    fresh_minutes = int(settings.VERIFYGH.get("CATALOG_PRICE_FRESH_MINUTES", 150))
    fresh = set()
    if fresh_minutes > 0:
        fresh = {code.lower() for code in ProviderService.objects.filter(
            provider=provider_row, cost_source="PROVIDER_API",
            last_synced_at__gte=timezone.now() - timedelta(minutes=fresh_minutes),
        ).values_list("provider_service_code", flat=True) if code}

    try:
        provider_countries = provider_client.get_countries()
        provider_services = provider_client.get_services(
            priority=priority_service_codes(), time_budget=time_budget, skip=fresh)
    except Exception as exc:
        message = f"{exc.__class__.__name__}: {exc}"
        logger.exception("catalog_sync_failed", extra={"provider": provider_client.key})
        Provider.objects.filter(pk=provider_row.pk).update(
            last_sync_error=message[:2000], last_synced_at=timezone.now()
        )
        summary["errors"].append(message)
        return summary

    primary = provider_client.key == settings.VERIFYGH["VERIFICATION_PROVIDER"]
    country_rows: dict[str, Country] = {}
    for dto in provider_countries:
        code = dto.code.upper()
        country, created = Country.objects.get_or_create(
            code=code,
            defaults={
                "name": dto.name,
                "dial_code": dto.dial_code,
                "flag_emoji": COUNTRY_FLAGS.get(code, ""),
            },
        )
        # Refresh provider-owned fields only; is_enabled stays ours.
        updates = {}
        # Only the primary provider renames a country; a second one (5SIM
        # calls the US "USA") would otherwise rename it back and forth.
        if country.name != dto.name and dto.name and primary:
            updates["name"] = dto.name
        if dto.dial_code and country.dial_code != dto.dial_code:
            updates["dial_code"] = dto.dial_code
        if not country.flag_emoji and COUNTRY_FLAGS.get(code):
            updates["flag_emoji"] = COUNTRY_FLAGS[code]
        if updates:
            Country.objects.filter(pk=country.pk).update(**updates)
            country.refresh_from_db()

        country_rows[code] = country
        summary["countries"] += 1 if created else 0

    service_rows: dict[str, Service] = {}
    for dto in provider_services:
        slug = dto.code.lower()
        if slug not in service_rows:
            from apps.catalog.presentation import PRESENTATION, bundled_icon_url

            category, accent = SERVICE_METADATA.get(slug, (ServiceCategory.OTHER, "#0F766E"))
            name, aliases, category, rank = PRESENTATION.get(
                slug, (dto.name, "", category, None)
            )
            service, created = Service.objects.get_or_create(
                slug=slug,
                defaults={
                    "name": name,
                    "aliases": aliases,
                    "category": category,
                    "accent_color": accent,
                    "icon_url": bundled_icon_url(slug, name),
                    "is_popular": rank is not None,
                    "popular_rank": rank or 100,
                    "supports_sms": dto.supports_sms,
                    "supports_voice": dto.supports_voice,
                },
            )
            service_rows[slug] = service
            summary["services"] += 1 if created else 0

    new_offerings: list = []
    changed_costs: list = []
    # Every existing row in one query; only rows that changed are written, so
    # a sync of tens of thousands of offerings (5SIM, every country) stays cheap.
    existing = {(row.service_id, row.country_id): row for row in
                ProviderService.objects.filter(provider=provider_row)
                .select_related("provider", "service", "country")}
    unchanged: list = []
    to_create: list = []
    to_update: list = []
    update_fields: set[str] = set()
    cost_changes: list = []
    from apps.catalog.marketplace import marketplace_country_codes

    selling = set(marketplace_country_codes())
    now = timezone.now()
    for dto in provider_services:
        slug = dto.code.lower()
        code = dto.country_code.upper()
        service = service_rows.get(slug)
        country = country_rows.get(code)
        if service is None or country is None:
            continue

        row = existing.get((service.pk, country.pk))
        previous = (row.cost_amount, row.cost_currency) if row else None
        cost_known = dto.cost is not None and dto.cost > 0
        fields = {
            "provider_service_code": dto.code,
            "cost_amount": dto.cost,
            "cost_currency": dto.currency,
            "cost_source": "PROVIDER_API" if cost_known else "NOT_SYNCED",
            **({"is_available": dto.available, "available_count": dto.available_count}
               if dto.reports_stock else {}),
            "supports_sms": dto.supports_sms,
            "supports_voice": dto.supports_voice,
            "ttl_minutes": dto.ttl_minutes,
        }

        if row is None:
            # Saved below in batches: a first sync of 15,000 rows one by one
            # outlasted the task's time limit (6 Dec 2026).
            row = ProviderService(provider=provider_row, service=service, country=country,
                                  last_synced_at=now, **fields)
            existing[(service.pk, country.pk)] = row
            to_create.append(row)
            new_offerings.append(row.pk)
        else:
            changed = {name: value for name, value in fields.items()
                       if getattr(row, name) != value}
            if changed and row._state.adding:
                for name, value in changed.items():  # listed twice; not saved yet
                    setattr(row, name, value)
            elif changed:
                for name, value in changed.items():
                    setattr(row, name, value)
                row.last_synced_at = row.updated_at = now
                to_update.append(row)
                update_fields.update(changed)
            else:
                unchanged.append(row.pk)
        summary["offerings"] += 1
        if cost_known and (previous is None or previous[0] != dto.cost
                           or previous[1] != dto.currency):
            record = _cost_change(row, previous, dto, selling)
            if record is not None:
                cost_changes.append(record)
            summary["cost_changes"] = summary.get("cost_changes", 0) + 1
            changed_costs.append(row.pk)
        if not dto.available:
            summary["unavailable"] += 1

    ProviderService.objects.bulk_create(to_create, batch_size=1000)
    # In batches too: one UPDATE per row outlasted the time limit when a
    # change touched all 17,600 5SIM rows at once (6 Dec 2026).
    if to_update:
        ProviderService.objects.bulk_update(
            to_update, [*sorted(update_fields), "last_synced_at", "updated_at"], batch_size=500)
    if cost_changes:
        from apps.pricing.models import ProviderCostChange

        ProviderCostChange.objects.bulk_create(cost_changes, batch_size=1000)
    for start in range(0, len(unchanged), 1000):
        ProviderService.objects.filter(pk__in=unchanged[start:start + 1000]).update(
            last_synced_at=now)

    Provider.objects.filter(pk=provider_row.pk).update(
        last_synced_at=timezone.now(), last_sync_error=""
    )

    summary["fresh_skipped"] = len(fresh)
    touched = changed_costs + new_offerings
    summary["price_changes"] = 0
    if touched or summary["services"] or summary["countries"]:
        # The marketplace response is cached; a sync that changed it must
        # invalidate it. One that changed nothing leaves the cache warm.
        from apps.catalog import marketplace
        from apps.catalog.views import MARKETPLACE_CACHE_KEY

        cache.delete(MARKETPLACE_CACHE_KEY)
        marketplace.invalidate()
    if touched:
        # A provider price change is a customer price change: write it down.
        # Only the offerings whose cost moved (or that are new) are repriced.
        from apps.pricing.history import refresh_offering_prices
        from apps.pricing.models import PriceChangeSource

        summary["price_changes"] = refresh_offering_prices(
            source=PriceChangeSource.PROVIDER_COST, reason="Catalogue sync",
            offering_ids=touched,
        )["changed"]

    logger.info("catalog_synced", extra=summary)
    return summary

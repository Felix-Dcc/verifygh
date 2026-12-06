from __future__ import annotations

import logging

from celery import shared_task

from apps.catalog.services import sync_catalog

logger = logging.getLogger("verifygh.catalog")


@shared_task(name="apps.catalog.tasks.sync_provider_catalog")
def sync_provider_catalog(adapter_key: str | None = None) -> dict:
    """Refresh services, countries, costs and availability from the provider."""
    return sync_catalog(adapter_key)


@shared_task(name="apps.catalog.tasks.recheck_stock")
def recheck_stock() -> dict:
    """Ask again about offerings shown out of stock, so they return by themselves."""
    from apps.catalog.stock import recheck_out_of_stock

    return recheck_out_of_stock()


@shared_task(name="apps.catalog.tasks.warm_marketplace")
def warm_marketplace() -> int:
    """Rebuild the priced catalogue before its cache expires.

    The rows live 45 seconds and take ~1.3 s to build for 2,000+ services, so
    without this a visitor paid that wait about once a minute (28 Nov 2026).
    Built here every 30 seconds, requests always find them cached.
    """
    from django.core.cache import cache

    from apps.catalog import marketplace as mp

    # With 150+ countries a run can outlast the 30-second schedule; never two
    # at once (the lock expires on its own if a worker dies mid-run).
    if not cache.add("warm-marketplace:running", 1, 120):
        return 0
    try:
        codes = mp.marketplace_country_codes()
        for code in codes:
            mp.country_rows(code, refresh=True)
            mp.popular_slugs(code, refresh=True)
        return len(codes)
    finally:
        cache.delete("warm-marketplace:running")

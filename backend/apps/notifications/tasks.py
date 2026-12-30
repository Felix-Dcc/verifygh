from __future__ import annotations

import logging

import requests
from celery import shared_task
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger("verifygh.notifications")

#: Staff are told when Brevo credits fall to each of these: about a week of normal
#: sending, then the last chance to be told by email.
EMAIL_CREDITS_LOW = 1000
EMAIL_CREDITS_CRITICAL = 200
#: While credits stay low, one reminder a day.
EMAIL_CREDITS_REMIND_SECONDS = 24 * 3600


@shared_task(name="apps.notifications.tasks.deliver_staff_alert", ignore_result=True)
def deliver_staff_alert(**payload) -> int:
    """Send a staff alert (apps/notifications/staff.py) from the worker."""
    from apps.notifications.staff import deliver

    return deliver(**payload)


@shared_task(name="apps.notifications.tasks.check_email_credits")
def check_email_credits() -> int | None:
    """Beat: alert admins before the Brevo credits run out. Returns credits left."""
    from apps.accounts.constants import AdminPermission
    from apps.notifications.brevo import credits_left
    from apps.notifications.staff import alert_staff

    if not settings.BREVO_API_KEY:
        return None
    try:
        left = credits_left()
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        logger.warning("email_credits_check_failed", extra={"error": exc.__class__.__name__})
        return None

    low_key, critical_key = "email-credits-alert:low", "email-credits-alert:critical"
    if left > EMAIL_CREDITS_LOW:
        # Topped up: the next shortage is a new one, told at once.
        cache.delete_many([low_key, critical_key])
        return left

    critical = left <= EMAIL_CREDITS_CRITICAL
    if cache.add(critical_key if critical else low_key, 1, EMAIL_CREDITS_REMIND_SECONDS):
        alert_staff(
            permission=AdminPermission.MAINTENANCE_MANAGE,
            event="STAFF_EMAIL_CREDITS",
            title=f"Email credits {'almost gone' if critical else 'running low'}: {left:,} left",
            body=("When they run out, customers stop getting sign-up codes, password resets and "
                  "receipts. Add credits in Brevo > Usage and plan."),
            link="/admin/system",
            reference="brevo-credits",
        )
    return left

"""Remove the SMSPool and NumberOTP suppliers (owner's decision, 5 Dec 2026).

Their adapters are gone. Neither sold a number, so each row goes with the
price list synced from it. A row with any history (an order, a rental, a
number record, a funding entry) is kept, switched off, rather than deleted.
"""

from django.db import migrations, transaction
from django.db.models import ProtectedError

KEYS = ("smspool", "numberotp")


def remove(apps, schema_editor):
    Provider = apps.get_model("catalog", "Provider")
    for provider in Provider.objects.filter(adapter_key__in=KEYS):
        try:
            with transaction.atomic():
                provider.delete()
        except ProtectedError:
            Provider.objects.filter(pk=provider.pk).update(is_enabled=False)


class Migration(migrations.Migration):
    # Every app with a foreign key to Provider, so the delete sees them all.
    dependencies = [
        ("catalog", "0013_service_logo_table"),
        ("orders", "0007_order_refunded_amount"),
        ("rentals", "0001_initial"),
        ("numbers", "0003_issue_customer_reply_text"),
        ("funding", "0003_alert_resolution"),
        ("pricing", "0005_round_up_to_half_cedi"),
    ]

    operations = [migrations.RunPython(remove, migrations.RunPython.noop)]

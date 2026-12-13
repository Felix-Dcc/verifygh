"""HeroSMS sells only WhatsApp, Telegram and Facebook (owner, 13 Dec 2026).
Sync does not remove rows a supplier stops listing, so the rest go here."""

from django.db import migrations

SOLD = ["whatsapp", "telegram", "facebook"]


def forwards(apps, schema_editor):
    ProviderService = apps.get_model("catalog", "ProviderService")
    ProviderService.objects.filter(provider__adapter_key="herosms").exclude(
        service__slug__in=SOLD).delete()


class Migration(migrations.Migration):
    dependencies = [("catalog", "0018_herosms_stops_canada")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]

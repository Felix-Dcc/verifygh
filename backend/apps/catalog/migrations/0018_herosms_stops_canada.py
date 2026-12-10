"""HeroSMS no longer sells Canada (owner, 10 Dec 2026): its numbers there are
almost all virtual and no codes arrived. Sync does not remove rows a supplier
stops listing, so its Canada listings go here."""

from django.core.cache import cache
from django.db import migrations


def forwards(apps, schema_editor):
    ProviderService = apps.get_model("catalog", "ProviderService")
    ProviderService.objects.filter(provider__adapter_key="herosms", country__code="CA").delete()
    cache.delete("herosms:countries")  # the cached country map still has Canada


class Migration(migrations.Migration):
    dependencies = [("catalog", "0017_remove_fivesim_offerings")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]

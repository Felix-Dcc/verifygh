"""5SIM removed at the owner's ask (9 Dec 2026).

Its listings go. Its provider row stays, switched off and unauthorised, because
23 settled orders point at it; admin lists hide providers with no adapter.
"""

from django.db import migrations


def forwards(apps, schema_editor):
    Provider = apps.get_model("catalog", "Provider")
    ProviderService = apps.get_model("catalog", "ProviderService")
    ProviderService.objects.filter(provider__adapter_key="fivesim").delete()
    Provider.objects.filter(adapter_key="fivesim").update(is_enabled=False,
                                                          resale_authorized=False)


class Migration(migrations.Migration):
    dependencies = [("catalog", "0016_country_names_from_5sim")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]

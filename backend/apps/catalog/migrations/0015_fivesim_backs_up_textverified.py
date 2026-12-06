"""5SIM is the second supplier: TextVerified first wherever both sell.

Both rows had the default priority (100), which would have let the cheaper
of the two lead. Purchases and the shop order by priority, then cost.
"""

from django.db import migrations


def forwards(apps, schema_editor):
    Provider = apps.get_model("catalog", "Provider")
    Provider.objects.filter(adapter_key="fivesim", priority=100).update(priority=200)


class Migration(migrations.Migration):
    dependencies = [("catalog", "0014_remove_smspool_numberotp")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]

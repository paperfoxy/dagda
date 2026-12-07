"""Re-file step buckets saved before 0.6.28: a day spread evenly whose last bucket was
cut short by a sync during the day failed the evenness check, so its first five hours
went onto the day before (Ben, 7 Dec). Then each day's phone total is summed again."""

from django.db import migrations


def resettle(apps, schema_editor):
    from trackers.steps import services

    services.resettle(apps.get_model("steps", "StepBucket"), apps.get_model("steps", "StepDay"))


class Migration(migrations.Migration):
    dependencies = [("steps", "0003_resettle_spread_days")]

    operations = [migrations.RunPython(resettle, migrations.RunPython.noop)]

"""Sleep stages saved before review 4 kept Health Connect's code ("4"); store names."""

from django.db import migrations

NAMES = {
    "0": "unknown",
    "1": "awake",
    "2": "sleeping",
    "3": "out of bed",
    "4": "light",
    "5": "deep",
    "6": "rem",
    "7": "awake in bed",
}


def rename(apps, schema_editor):
    Night = apps.get_model("sleep", "Night")
    for night in Night.objects.exclude(stages=[]):
        stages = [dict(s, stage=NAMES.get(str(s.get("stage")), s.get("stage"))) for s in night.stages]
        if stages != night.stages:
            night.stages = stages
            night.save(update_fields=["stages"])


class Migration(migrations.Migration):
    dependencies = [("sleep", "0001_initial")]

    operations = [migrations.RunPython(rename, migrations.RunPython.noop)]

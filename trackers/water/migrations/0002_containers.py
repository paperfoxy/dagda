"""Ben's containers (6 Dec): glass, bottle, mug and big mug. He measures them and types
the sizes into Settings > Water; until then brigit asks how much."""

from django.db import migrations

NAMES = ("glass", "bottle", "mug", "big mug")


def forward(apps, schema_editor):
    Container = apps.get_model("water", "Container")
    for order, name in enumerate(NAMES):
        Container.objects.get_or_create(name=name, defaults={"order": order})


def backward(apps, schema_editor):
    apps.get_model("water", "Container").objects.filter(name__in=NAMES, ml__isnull=True).delete()


class Migration(migrations.Migration):
    dependencies = [("water", "0001_initial")]

    operations = [migrations.RunPython(forward, backward)]

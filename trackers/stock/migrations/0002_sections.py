"""The starter shop sections (Ben, 9 Dec: a starter set you can edit; brigit files new
items into them without asking)."""

from django.db import migrations

SECTIONS = [
    "Fruit and veg",
    "Meat and fish",
    "Dairy and eggs",
    "Bakery",
    "Cupboard",
    "Frozen",
    "Drinks",
    "Household",
    "Toiletries",
]


def add(apps, schema_editor):
    Section = apps.get_model("stock", "Section")
    for order, name in enumerate(SECTIONS):
        Section.objects.get_or_create(name=name, defaults={"order": order})


class Migration(migrations.Migration):
    dependencies = [("stock", "0001_initial")]

    operations = [migrations.RunPython(add, migrations.RunPython.noop)]

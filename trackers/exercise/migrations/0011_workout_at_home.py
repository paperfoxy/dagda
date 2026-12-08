from django.db import migrations, models


def mark_home(apps, schema_editor):
    """Old workouts were at the gym, unless the title says home (Ben, 8 Dec)."""
    Workout = apps.get_model("exercise", "Workout")
    Workout.objects.filter(name__icontains="home").update(at_home=True)


class Migration(migrations.Migration):
    dependencies = [
        ("exercise", "0010_watch_never_makes_workouts"),
    ]

    operations = [
        migrations.AddField(
            model_name="workout",
            name="at_home",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(mark_home, migrations.RunPython.noop),
    ]

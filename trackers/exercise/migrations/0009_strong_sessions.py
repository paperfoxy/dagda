"""WatchSession.origin (the app that wrote it), and a clean-up of sessions already
stored that Strong wrote (Ben, 6 Dec): no origin was kept, but Strong's session spans
the whole visit, so it lies over the watch's own. Watch sessions follow one another,
so where two on a workout overlap by more than 5 minutes the longer one goes."""

from datetime import timedelta

from django.db import migrations, models

OVERLAP = timedelta(minutes=5)


def drop_covering(apps, schema_editor):
    WatchSession = apps.get_model("exercise", "WatchSession")
    by_workout: dict[int, list] = {}
    for s in WatchSession.objects.exclude(workout=None).order_by("started_at"):
        by_workout.setdefault(s.workout_id, []).append(s)
    for sessions in by_workout.values():
        gone: set[int] = set()
        for a in sessions:
            for b in sessions:
                if a.pk >= b.pk or a.pk in gone or b.pk in gone:
                    continue
                shared = min(a.ended_at, b.ended_at) - max(a.started_at, b.started_at)
                if shared > OVERLAP:
                    longer = a if a.ended_at - a.started_at >= b.ended_at - b.started_at else b
                    gone.add(longer.pk)
        WatchSession.objects.filter(pk__in=gone).delete()


class Migration(migrations.Migration):
    dependencies = [("exercise", "0008_drop_heart_rate")]

    operations = [
        migrations.AddField(
            model_name="watchsession",
            name="origin",
            field=models.CharField(
                blank=True, help_text="The app that wrote it to Health Connect.", max_length=120
            ),
        ),
        migrations.RunPython(drop_covering, migrations.RunPython.noop),
    ]

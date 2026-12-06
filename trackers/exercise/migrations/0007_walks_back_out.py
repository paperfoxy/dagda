"""Give back to Out and about any watch walk or hike that 0006 or the gym overlap rule
moved onto a gym workout (Ben, 6 Dec: he never walks on a treadmill, so a workout must
never pull a walk in)."""

from django.db import migrations

WALKS = ("walk", "stroll", "ramble", "wander", "hike", "hiking", "trek", "scramble")


def give_back(apps, schema_editor):
    Activity = apps.get_model("activity", "Activity")
    WatchSession = apps.get_model("exercise", "WatchSession")
    for s in WatchSession.objects.select_related("workout"):
        if not any(w in s.kind for w in WALKS):
            continue
        kind = s.kind.removeprefix("indoor ").strip() or "walk"
        if not Activity.objects.filter(external_key=s.external_key).exists():
            Activity.objects.create(
                kind=kind,
                started_at=s.started_at,
                duration_s=int((s.ended_at - s.started_at).total_seconds()),
                distance_m=round(s.distance_m) if s.distance_m else None,
                source="device",
                external_key=s.external_key,
                user=s.workout.user if s.workout_id else None,
            )
        workout = s.workout
        s.delete()
        if (
            workout is not None
            and workout.name.startswith("From watch")
            and not workout.exercises.exists()
            and not WatchSession.objects.filter(workout=workout).exists()
        ):
            workout.delete()  # a bare workout made only for this walk


class Migration(migrations.Migration):
    dependencies = [("exercise", "0006_move_indoor_rides")]

    operations = [migrations.RunPython(give_back, migrations.RunPython.noop)]

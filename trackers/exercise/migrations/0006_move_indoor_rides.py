"""Move watch sessions that Out and about took but that sit inside a gym workout (Ben,
6 Dec: indoor cycling filed by the watch as a bike ride) over to that workout."""

from datetime import timedelta

from django.db import migrations

GUESS = timedelta(minutes=60)
EDGE = timedelta(minutes=10)
WALKS = ("walk", "stroll", "ramble", "wander", "hike", "hiking", "trek", "scramble")


def move(apps, schema_editor):
    Activity = apps.get_model("activity", "Activity")
    Workout = apps.get_model("exercise", "Workout")
    WatchSession = apps.get_model("exercise", "WatchSession")
    for a in Activity.objects.filter(source="device", external_key__isnull=False):
        if any(w in a.kind for w in WALKS):
            continue  # walks stay Out and about's (Ben, 6 Dec)
        start = a.started_at
        end = start + timedelta(seconds=a.duration_s or 0)
        found = None
        for w in Workout.objects.filter(
            started_at__lt=end + EDGE, started_at__gt=start - timedelta(hours=6)
        ):
            w_end = w.started_at + (
                timedelta(seconds=w.duration_seconds) if w.duration_seconds else GUESS
            )
            for s in WatchSession.objects.filter(workout=w):
                w_end = max(w_end, s.ended_at)
            if w.started_at - EDGE < end and start < w_end + EDGE:
                found = w
                break
        if found is None:
            continue
        kind = f"indoor {a.kind}" if a.kind in ("bike ride", "run") else a.kind
        WatchSession.objects.update_or_create(
            external_key=a.external_key,
            defaults={
                "kind": kind,
                "started_at": start,
                "ended_at": end,
                "distance_m": a.distance_m,
                "workout": found,
            },
        )
        a.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("exercise", "0005_watch_sessions"),
        ("activity", "0003_cancel_and_stop"),
    ]

    operations = [migrations.RunPython(move, migrations.RunPython.noop)]

"""Ben, 6 Dec: a Gym workout only comes from a Strong import or typing it, never from the
watch. Bare "From watch" workouts nothing was added to go, and their watch sessions
become Out and about activities (any pending "what did you do?" question for them is
cancelled). Bare workouts that got exercises (Ben answered brigit) stay. Watch "other
workout" sessions are dropped from both trackers."""

from django.db import migrations

BARE = "From watch"
OTHER = "workout"  # Health Connect "other workout"
OPEN_JOBS = ("blocked", "queued", "running", "needs_input")


def forwards(apps, schema_editor):
    Workout = apps.get_model("exercise", "Workout")
    WatchSession = apps.get_model("exercise", "WatchSession")
    Activity = apps.get_model("activity", "Activity")
    Job = apps.get_model("journal", "Job")
    Clarification = apps.get_model("journal", "Clarification")

    WatchSession.objects.filter(kind__in=(OTHER, "indoor " + OTHER)).delete()
    Activity.objects.filter(kind=OTHER, source="device").delete()

    for w in Workout.objects.filter(name__startswith=BARE):
        if w.exercises.exists():
            continue
        sessions = list(WatchSession.objects.filter(workout=w))
        asked = {s.asked_id for s in sessions if s.asked_id}
        for s in sessions:
            Activity.objects.update_or_create(
                external_key=s.external_key,
                defaults={
                    "kind": s.kind.removeprefix("indoor "),
                    "started_at": s.started_at,
                    "duration_s": int((s.ended_at - s.started_at).total_seconds()),
                    "duration_estimated": False,
                    "distance_m": round(s.distance_m) if s.distance_m else None,
                    "distance_estimated": False,
                    "source": "device",
                    "user_id": w.user_id,
                },
            )
            s.delete()
        if asked:
            jobs = Job.objects.filter(entry_id__in=asked, status__in=OPEN_JOBS)
            Clarification.objects.filter(job__in=jobs, status="open").update(status="dismissed")
            jobs.update(status="cancelled")
        w.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("exercise", "0009_strong_sessions"),
        ("activity", "0003_cancel_and_stop"),
        ("journal", "0021_drop_heart_rate"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]

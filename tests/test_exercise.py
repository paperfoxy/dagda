from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from trackers.exercise import services
from trackers.exercise.models import ExerciseType, Set, Workout
from trackers.exercise.strong import import_strong, parse_duration
from trackers.exercise.tracker import ExerciseTracker, LogWorkoutArgs

pytestmark = pytest.mark.django_db

STRONG_HEADER = (
    "Date,Workout Name,Duration,Exercise Name,Set Order,Weight,Reps,Distance,Seconds,"
    "Notes,Workout Notes,RPE\n"
)
STRONG_CSV = (
    STRONG_HEADER
    + """2026-11-30 07:30:00,Push,1h 5m,Bench Press (Barbell),W,40,10,0,0,,Felt good,
2026-11-30 07:30:00,Push,1h 5m,Bench Press (Barbell),1,60,8,0,0,,Felt good,8
2026-11-30 07:30:00,Push,1h 5m,Bench Press (Barbell),2,60,8,0,0,,Felt good,8.5
2026-11-30 07:30:00,Push,1h 5m,Bench Press (Barbell),Rest Timer,0,0,0,90,,Felt good,
2026-11-30 07:30:00,Push,1h 5m,Overhead Press (Barbell),1,40,6,0,0,,Felt good,
2026-12-01 18:00:00,Run,27m,Running,1,0,0,5,1620,,,
"""
)


def _now():
    return timezone.make_aware(datetime(2026, 12, 2, 9, 0))


def test_parse_duration():
    assert parse_duration("1h 5m") == 3900
    assert parse_duration("27m") == 1620
    assert parse_duration("45s") == 45
    assert parse_duration("3600") == 3600
    assert parse_duration("") is None


def test_strong_import_and_reimport_is_idempotent():
    report = import_strong(STRONG_CSV)
    assert (report.workouts_new, report.sets_new, report.rows_skipped) == (2, 5, 1)
    push = Workout.objects.get(name="Push")
    assert push.duration_seconds == 3900
    assert push.notes == "Felt good"
    bench_sets = Set.objects.filter(workout_exercise__exercise__name="Bench Press (Barbell)")
    assert [s.kind for s in bench_sets] == ["warmup", "normal", "normal"]
    assert bench_sets[2].rpe == 8.5
    run = Set.objects.get(workout_exercise__exercise__name="Running")
    assert (run.distance_m, run.duration_s, run.reps, run.weight_kg) == (5000, 1620, None, None)

    again = import_strong(STRONG_CSV)
    assert (again.workouts_new, again.sets_new, again.sets_unchanged) == (0, 0, 5)
    assert Set.objects.count() == 5


def test_strong_reimport_adds_new_rows_and_updates_edits():
    import_strong(STRONG_CSV)
    newer = (
        STRONG_CSV.replace("Bench Press (Barbell),2,60,8", "Bench Press (Barbell),2,62.5,8")
        + "2026-12-02 07:00:00,Pull,50m,Deadlift (Barbell),1,120,5,0,0,,,\n"
    )
    report = import_strong(newer)
    assert (report.workouts_new, report.sets_new, report.sets_changed) == (1, 1, 1)
    assert Set.objects.filter(weight_kg=62.5).count() == 1


def test_strong_dry_run_changes_nothing():
    report = import_strong(STRONG_CSV, dry_run=True)
    assert report.sets_new == 5
    assert Workout.objects.count() == 0


def test_strong_pounds_and_semicolons():
    csv_text = (
        "Date;Workout Name;Exercise Name;Set Order;Weight;Reps;Weight Unit\n"
        "2026-11-30 07:30:00;Push;Bench Press (Barbell);1;135;5;lbs\n"
    )
    import_strong(csv_text)
    assert Set.objects.get().weight_kg == pytest.approx(61.23, abs=0.01)


def test_strong_rejects_other_files():
    with pytest.raises(ValueError, match="Missing columns"):
        import_strong("a,b\n1,2\n")


STRONG_2026 = (Path(__file__).parent / "fixtures" / "strong_2026.csv").read_text()


def test_strong_current_export_layout():
    report = import_strong(STRONG_2026)
    assert (report.workouts_new, report.sets_new, report.rows_skipped) == (3, 38, 0)
    assert report.problems == []
    morning = Workout.objects.get(name="Morning Workout")
    assert morning.duration_seconds == 1683
    assert morning.started_at == datetime(2026, 1, 26, 7, 29, 37, tzinfo=ZoneInfo("Europe/London"))
    assert [we.exercise.name for we in morning.exercises.order_by("order")] == [
        "Cycling (Indoor)",
        "Bicep Curl (Machine)",
        "Lat Pulldown (Cable)",
        "Chest Fly",
    ]
    ride = Set.objects.get(
        workout_exercise__workout=morning, workout_exercise__exercise__name="Cycling (Indoor)"
    )
    assert (ride.distance_m, ride.duration_s, ride.reps, ride.weight_kg) == (9940, 1200, None, None)
    press = Set.objects.filter(
        workout_exercise__exercise__name="Chest Press (Machine)",
        workout_exercise__workout__started_at__date=date(2026, 1, 29),
    ).order_by("order")
    assert [(s.weight_kg, s.reps) for s in press] == [(27.3, 15), (25, 15), (25, 15), (25, 15)]

    again = import_strong(STRONG_2026)
    assert (again.workouts_new, again.sets_new, again.sets_unchanged) == (0, 0, 38)


def test_strong_current_layout_units_set_types_and_notes():
    csv_text = (
        "Date,Timezone,Workout,Workout Duration (s),Group,Exercise,Set,Weight (lbs),Reps,RPE,"
        "Distance (km),Duration (s),Rest Timer (s),Workout Notes,Exercise Notes\n"
        + "".join(
            f"2026-06-01 08:00:00,America/New_York (-04:00),Push,3600,,{rest}\n"
            for rest in (
                "Bench Press (Barbell),W,95,10,,,,90,Hot gym,Elbows in",
                "Bench Press (Barbell),1,135,5,8,,,90,Hot gym,Elbows in",
                "Running,1,,,,5,1500,,Hot gym,",
            )
        )
    )
    import_strong(csv_text)
    push = Workout.objects.get()
    assert push.notes == "Hot gym"
    assert push.started_at == datetime(2026, 6, 1, 12, 0, tzinfo=ZoneInfo("UTC"))
    bench = Set.objects.filter(workout_exercise__exercise__name="Bench Press (Barbell)").order_by(
        "order"
    )
    assert [s.kind for s in bench] == ["warmup", "normal"]
    assert bench[1].weight_kg == pytest.approx(61.23, abs=0.01)
    assert bench[1].rpe == 8
    assert bench[0].workout_exercise.notes == "Elbows in"
    run = Set.objects.get(workout_exercise__exercise__name="Running")
    assert run.distance_m == 5000


def test_strong_new_layout_matches_old_import():
    """Workouts imported from the old layout aren't duplicated by the new one."""
    old = (
        STRONG_HEADER + "2026-01-26 07:29:37,Morning Workout,28m,"
        "Bicep Curl (Machine),1,23,15,0,0,,,\n"
    )
    import_strong(old)
    report = import_strong(STRONG_2026)
    assert report.sets_unchanged == 1
    assert Workout.objects.filter(name="Morning Workout").count() == 1


def test_import_command(tmp_path, capsys):
    path = tmp_path / "strong.csv"
    path.write_text(STRONG_CSV)
    call_command("import_strong", str(path), "--dry-run")
    assert "Dry run" in capsys.readouterr().out
    call_command("import_strong", str(path))
    assert Workout.objects.count() == 2


def test_log_workout_tool_handles_runs_and_names():
    ExerciseType.objects.create(name="Bench Press (Barbell)")
    ctx = ToolContext(now=_now())
    args = LogWorkoutArgs.model_validate(
        {
            "date": "yesterday",
            "start_time": "18:00",
            "name": "Run",
            "duration_minutes": 27,
            "exercises": [
                {"name": "  running ", "sets": [{"distance_km": 5, "duration_minutes": 27}]},
                {"name": "bench press (barbell)", "sets": [{"reps": 8, "weight_kg": 60}]},
            ],
        }
    )
    tool = next(t for t in ExerciseTracker().tools() if t.name == "log_workout")
    result = tool.handler(ctx, args)
    assert result.ok
    workout = Workout.objects.get()
    assert timezone.localtime(workout.started_at).date() == date(2026, 12, 1)
    assert timezone.localtime(workout.started_at).hour == 18
    assert workout.duration_seconds == 1620
    assert ExerciseType.objects.count() == 2  # bench matched case-insensitively
    run = Set.objects.get(distance_m__isnull=False)
    assert (run.distance_m, run.duration_s) == (5000, 1620)


def test_log_workout_rejects_empty_sets():
    with pytest.raises(ValueError, match="no reps"):
        services.log_workout(day=date(2026, 12, 1), exercises=[("Bench", [services.SetData()])])


def test_args_reject_extra_fields_and_bad_times():
    with pytest.raises(ValueError):
        LogWorkoutArgs.model_validate(
            {"exercises": [{"name": "x", "sets": [{"reps": 1}]}], "colour": "red"}
        )
    with pytest.raises(ValueError):
        LogWorkoutArgs.model_validate(
            {"start_time": "7pm", "exercises": [{"name": "x", "sets": [{"reps": 1}]}]}
        )


def test_context_lists_known_exercises_and_last_workout():
    import_strong(STRONG_CSV)
    text = ExerciseTracker().context(ToolContext(now=_now()))
    assert "Bench Press (Barbell)" in text
    assert "Last workout: Run" in text


def test_strong_import_page_preview_then_confirm(logged_in):
    url = reverse("exercise:strong_import")
    upload = SimpleUploadedFile("strong.csv", STRONG_CSV.encode(), content_type="text/csv")
    response = logged_in.post(url, {"csv_file": upload, "weight_unit": "kg", "distance_unit": "km"})
    assert response.status_code == 200
    assert b"<b>5</b><span>new sets</span>" in response.content
    assert Workout.objects.count() == 0
    response = logged_in.post(url, {"action": "confirm"})
    assert response.status_code == 302
    assert Workout.objects.count() == 2


def test_strong_import_page_shows_bad_file_error(logged_in):
    upload = SimpleUploadedFile("x.csv", b"a,b\n1,2\n", content_type="text/csv")
    response = logged_in.post(
        reverse("exercise:strong_import"),
        {"csv_file": upload, "weight_unit": "kg", "distance_unit": "km"},
    )
    assert b"Missing columns" in response.content


def test_workout_pages(logged_in):
    import_strong(STRONG_CSV)
    response = logged_in.get(reverse("exercise:workout_list") + "?week=2026-11-30")
    assert b"Push" in response.content
    assert b"Overhead Press (Barbell)" in response.content
    workout = Workout.objects.get(name="Push")
    response = logged_in.get(workout.get_absolute_url())
    assert b"Overhead Press (Barbell)" in response.content
    assert b"warm-up" in response.content


def test_exercise_pages_need_login(client):
    assert client.get(reverse("exercise:workout_list")).status_code == 302


def _bench(weight=60, reps=8):
    return [("Bench Press", [services.SetData(reps=reps, weight_kg=weight)])]


def test_same_day_logs_join_one_session():
    day = date(2026, 12, 2)
    first, created = services.log_workout(day=day, exercises=_bench(), now=_now())
    assert created
    later = _now().replace(hour=10)
    second, created = services.log_workout(
        day=day,
        exercises=_bench(70, 5) + [("Squat", [services.SetData(reps=5, weight_kg=100)])],
        name="Push",
        now=later,
    )
    assert not created and second.pk == first.pk
    assert Workout.objects.count() == 1
    second.refresh_from_db()
    assert second.name == "Push"
    exercises = list(second.exercises.order_by("order"))
    assert [we.exercise.name for we in exercises] == ["Bench Press", "Squat"]
    assert [s.order for s in exercises[0].sets.all()] == [1, 2]
    assert str(exercises[0].best_set()) == str(exercises[0].sets.get(order=2))


def test_new_session_and_time_gap_start_new_workouts():
    day = date(2026, 12, 2)
    services.log_workout(day=day, exercises=_bench(), now=_now())
    _, created = services.log_workout(day=day, exercises=_bench(), now=_now(), new_session=True)
    assert created
    _, created = services.log_workout(
        day=day, exercises=_bench(), now=_now(), start_time=datetime(1, 1, 1, 19, 0).time()
    )
    assert created
    assert Workout.objects.count() == 3


def test_typed_logs_do_not_join_strong_workouts():
    import_strong(STRONG_CSV)
    _, created = services.log_workout(day=date(2026, 12, 1), exercises=_bench(), now=_now())
    assert created


def test_merge_workouts_keeps_all_sets():
    day = date(2026, 12, 2)
    a, _ = services.log_workout(day=day, exercises=_bench(), now=_now(), new_session=True)
    b, _ = services.log_workout(day=day, exercises=_bench(80, 3), now=_now(), new_session=True)
    target = services.merge_workouts([b, a])
    assert Workout.objects.count() == 1
    assert target.exercises.get().sets.count() == 2
    with pytest.raises(ValueError):
        services.merge_workouts([target])


def test_workout_list_shows_the_week(logged_in):
    services.log_workout(day=date(2026, 12, 2), exercises=_bench(), name="Push", now=_now())
    url = reverse("exercise:workout_list") + "?week=2026-12-02"
    html = logged_in.get(url).content.decode()
    assert "30 Nov – 6 Dec" in html
    assert "Bench Press" in html
    assert "60 kg × 8" in html
    assert "cat-push" in html  # the card takes the push colour
    other = logged_in.get(reverse("exercise:workout_list") + "?week=2026-11-16").content.decode()
    assert "No workouts that week" in other
    assert logged_in.get(reverse("exercise:workout_list") + "?week=nonsense").status_code == 200

from datetime import date, time

import pytest
from django.urls import reverse

from trackers.exercise import records, services
from trackers.exercise.models import ExerciseType, Set
from trackers.exercise.services import SetData

pytestmark = pytest.mark.django_db


def _log(day, name, sets):
    return services.log_workout(
        day=day, start_time=time(18, 0), exercises=[(name, sets)], new_session=True
    )[0]


def _bench_history():
    _log(date(2026, 11, 1), "Bench", [SetData(reps=8, weight_kg=60)] * 3)
    _log(
        date(2026, 11, 8),
        "Bench",
        [SetData(reps=10, weight_kg=40, kind=Set.Kind.WARMUP), SetData(reps=5, weight_kg=70)],
    )
    _log(
        date(2026, 11, 15), "Bench", [SetData(reps=3, weight_kg=70), SetData(reps=12, weight_kg=50)]
    )
    return ExerciseType.objects.get(key="bench")


def test_e1rm():
    assert records.e1rm(100, 1) == 100
    assert records.e1rm(60, 8) == pytest.approx(76)
    assert records.e1rm(60, 15) == pytest.approx(90)  # 15 reps is the cut-off
    assert records.e1rm(60, 16) is None
    assert records.e1rm(None, 8) is None


def test_personal_records_for_a_lift():
    found = {r.label: r for r in records.personal_records(_bench_history())}
    assert found["Heaviest"].value == "70 kg × 5"
    assert found["Heaviest"].at.date() == date(2026, 11, 8)
    assert found["Best estimated 1RM"].value == "81.7 kg (70 kg × 5)"
    assert found["Most volume"].value == "1,440 kg"
    assert "Most reps" not in found and "Longest distance" not in found


def test_warmups_never_count():
    _log(date(2026, 11, 1), "Bench", [SetData(reps=1, weight_kg=200, kind=Set.Kind.WARMUP)])
    _log(date(2026, 11, 2), "Bench", [SetData(reps=5, weight_kg=60)])
    found = {r.label: r.value for r in records.personal_records(ExerciseType.objects.get())}
    assert found["Heaviest"] == "60 kg × 5"


def test_sessions_mark_the_records_they_set():
    first, second, third = records.history(_bench_history())
    assert first.records == []  # the first session is the baseline
    assert set(second.records) == {"Heaviest", "Best estimated 1RM"}
    assert third.records == []  # 70 kg × 3 is not heavier than 70 kg × 5
    assert third.best.summary() == "70 kg × 3"


def test_cardio_records():
    _log(date(2026, 11, 1), "Running", [SetData(distance_m=5000, duration_s=1800)])
    _log(date(2026, 11, 5), "Running", [SetData(distance_m=10000, duration_s=3900)])
    found = {r.label: r.value for r in records.personal_records(ExerciseType.objects.get())}
    assert found["Longest distance"] == "10 km in 65:00"
    assert found["Fastest pace"] == "6:00 per km (5 km in 30:00)"
    assert "Heaviest" not in found and "Most volume" not in found


def test_bodyweight_and_timed_records():
    _log(date(2026, 11, 1), "Pull up", [SetData(reps=8), SetData(reps=11)])
    _log(date(2026, 11, 1), "Plank", [SetData(duration_s=95)])
    pulls = {
        r.label: r.value for r in records.personal_records(ExerciseType.objects.get(key="pull up"))
    }
    plank = {
        r.label: r.value for r in records.personal_records(ExerciseType.objects.get(key="plank"))
    }
    assert pulls == {"Most reps": "11 reps"}
    assert plank == {"Longest time": "1:35"}


def test_exercise_pages(logged_in):
    bench = _bench_history()
    listing = logged_in.get(reverse("exercise:exercise_list")).content.decode()
    assert "Bench" in listing and "3 sessions" in listing
    page = logged_in.get(reverse("exercise:exercise_detail", args=[bench.pk])).content.decode()
    assert "Personal records" in page and "70 kg × 5" in page and ">PR<" in page
    workout = bench.uses.first().workout
    detail = logged_in.get(workout.get_absolute_url()).content.decode()
    assert reverse("exercise:exercise_detail", args=[bench.pk]) in detail

from datetime import date, datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from journal.models import Profile, body_weight_kg
from trackers.exercise import calories, services
from trackers.exercise.models import ExerciseType, Set, Workout

pytestmark = pytest.mark.django_db


def _now():
    return timezone.make_aware(datetime(2026, 12, 2, 9, 0))


def _exercise(name):
    return services.get_or_create_exercise(name)


def test_strength_set_uses_reps_for_time():
    s = Set(reps=10, weight_kg=100)
    # squat is 6 MET; 10 reps x 4 s = 40 s; 80 kg -> 6 * 80 * 40 / 3600
    assert calories.set_kcal(_exercise("Squat (Barbell)"), s, 80) == pytest.approx(5.333, 0.01)
    assert calories.set_met(_exercise("Bicep Curl (Dumbbell)"), s) == calories.STRENGTH_DEFAULT


def test_run_met_depends_on_pace():
    run = _exercise("Running")
    slow = Set(distance_m=5000, duration_s=45 * 60)  # 6.7 km/h
    fast = Set(distance_m=5000, duration_s=25 * 60)  # 12 km/h
    assert calories.set_met(run, slow) < calories.set_met(run, fast)
    # 5 km in 27 min at 80 kg is roughly 400 kcal
    assert calories.set_kcal(run, Set(distance_m=5000, duration_s=1620), 80) == pytest.approx(
        400, rel=0.15
    )


def test_met_override_wins():
    ex = ExerciseType.objects.create(name="Sled Push", met=10)
    assert calories.set_met(ex, Set(reps=1)) == 10


def test_workout_total_counts_rest():
    workout, _ = services.log_workout(
        day=date(2026, 12, 2),
        exercises=[("Bench Press", [services.SetData(reps=8, weight_kg=60)] * 3)],
        now=_now(),
    )
    workout = Workout.objects.prefetch_related("exercises__exercise", "exercises__sets").get()
    calories.annotate_workout(workout, 80)
    sets_total = sum(s.kcal for we in workout.exercises.all() for s in we.sets.all())
    assert workout.kcal > sets_total  # two 90 s rests added
    calories.annotate_workout(workout, None)
    assert workout.kcal is None


def test_settings_page_and_pages_show_kcal(logged_in, user):
    services.log_workout(
        day=date(2026, 12, 2),
        exercises=[("Bench Press", [services.SetData(reps=8, weight_kg=60)])],
        now=_now(),
    )
    html = logged_in.get(reverse("exercise:workout_list") + "?week=2026-12-02").content.decode()
    assert "Add your body weight" in html
    response = logged_in.post(reverse("settings"), {"body_weight_kg": "82.5"})
    assert response.status_code == 302
    assert Profile.objects.get(user=user).body_weight_kg == 82.5
    assert body_weight_kg() == 82.5
    html = logged_in.get(reverse("exercise:workout_list") + "?week=2026-12-02").content.decode()
    assert "kcal" in html
    detail = logged_in.get(Workout.objects.get().get_absolute_url()).content.decode()
    assert detail.count("kcal") >= 3


@pytest.mark.parametrize(
    ("name", "cardio"),
    [
        ("Seated Row (Cable)", False),
        ("Bent Over Row (Barbell)", False),
        ("Rowing (Machine)", True),
        ("Running (Outdoor)", True),
    ],
)
def test_rows_are_lifts_but_rowing_is_cardio(name, cardio):
    assert calories.is_cardio(ExerciseType(name=name, key=name.lower())) is cardio

"""Gym sessions tagged at the gym or at home (Ben, 8 Dec)."""

from datetime import timedelta

import pytest

from tests.test_exercise_page import WEEK, _workout
from trackers.exercise import page

pytestmark = pytest.mark.django_db


def _home(d, name="Push"):
    w = _workout(d, name)
    w.at_home = True
    w.save(update_fields=["at_home"])
    return w


def test_home_sessions_are_not_gym_visits():
    _workout(WEEK, "Push")
    _home(WEEK + timedelta(days=1))
    _home(WEEK - timedelta(days=7))
    gym = page.gym_tracker(WEEK)
    assert gym["visits"] == 1
    assert gym["lamps"] == ["lit", "", "", ""]
    assert gym["total"] == 1


def test_home_and_gym_same_day_is_one_visit():
    _home(WEEK)
    _workout(WEEK, "Pull")
    assert page.gym_tracker(WEEK)["visits"] == 1


# --- brigit, Strong, old workouts -----------------------------------------------------

from datetime import date, datetime, time  # noqa: E402

from django.urls import reverse  # noqa: E402
from django.utils import timezone  # noqa: E402

from agent.contract import ToolContext  # noqa: E402
from tests.test_exercise import STRONG_HEADER  # noqa: E402
from trackers.calendar import services as cal  # noqa: E402
from trackers.calendar.categories import get_or_make  # noqa: E402
from trackers.calendar.models import Calendar, Event  # noqa: E402
from trackers.exercise.models import Workout  # noqa: E402
from trackers.exercise.strong import import_strong  # noqa: E402
from trackers.exercise.tracker import ExerciseTracker, LogWorkoutArgs, UpdateWorkoutArgs  # noqa: E402


def _tool(name):
    return next(t for t in ExerciseTracker().tools() if t.name == name)


def _log(**extra):
    args = {
        "date": "today",
        "start_time": "18:00",
        "exercises": [{"name": "Curl (Dumbbell)", "sets": [{"reps": 10, "weight_kg": 12}]}],
        **extra,
    }
    now = timezone.make_aware(datetime(2026, 12, 2, 19, 0))
    return _tool("log_workout").handler(ToolContext(now=now), LogWorkoutArgs.model_validate(args))


def test_brigit_assumes_the_gym_unless_told_home():
    _log()
    assert Workout.objects.get().at_home is False


def test_brigit_logs_at_home_and_never_joins_a_gym_session():
    _log()
    result = _log(at_home=True, start_time="18:30")
    assert result.ok and "at home" in result.message
    assert sorted(Workout.objects.values_list("at_home", flat=True)) == [False, True]


def test_brigit_can_move_a_workout_home():
    _log()
    w = Workout.objects.get()
    args = UpdateWorkoutArgs.model_validate({"workout_id": w.pk, "at_home": True})
    assert _tool("update_workout").handler(ToolContext(now=timezone.now()), args).ok
    w.refresh_from_db()
    assert w.at_home is True


def test_strong_routine_named_home_is_at_home():
    import_strong(
        STRONG_HEADER
        + "2026-11-30 07:30:00,Home push,30m,Curl (Dumbbell),1,12,10,0,0,,,\n"
        + "2026-12-01 07:30:00,Push,1h,Bench Press (Barbell),1,60,8,0,0,,,\n"
    )
    assert dict(Workout.objects.values_list("name", "at_home")) == {
        "Home push": True,
        "Push": False,
    }


def test_old_workouts_with_home_in_the_title_move_home():
    from importlib import import_module

    from django.apps import apps

    mark_home = import_module("trackers.exercise.migrations.0011_workout_at_home").mark_home
    Workout.objects.create(name="Push", started_at=timezone.now())
    Workout.objects.create(name="HOME arms", started_at=timezone.now())
    mark_home(apps, None)
    assert dict(Workout.objects.values_list("name", "at_home")) == {
        "Push": False,
        "HOME arms": True,
    }


# --- Calendar ------------------------------------------------------------------------

MON = date(2026, 12, 7)


def _cal_at(day, h):
    return timezone.make_aware(datetime.combine(day, time(h)))


def _gym_event(day):
    gym, _ = get_or_make("Gym")
    start = _cal_at(day, 18)
    return Event.objects.create(
        calendar=Calendar.default(), title="Gym", start=start,
        end=start + timedelta(hours=1), category=gym,
    )  # fmt: skip


def test_home_session_doesnt_tick_gym_off_and_isnt_missed():
    _gym_event(MON)
    Workout.objects.create(name="Arms", started_at=_cal_at(MON, 19), at_home=True)
    Workout.objects.create(
        name="Arms", started_at=_cal_at(MON + timedelta(days=1), 19), at_home=True
    )
    days = cal.gym_days(MON, MON + timedelta(days=2), today=MON + timedelta(days=3))
    assert days[MON].state == "home" and days[MON].planned and not days[MON].workouts
    assert days[MON + timedelta(days=1)].state == "home"
    assert days[MON + timedelta(days=2)].state == ""


def test_gym_beats_home_on_the_same_day():
    Workout.objects.create(started_at=_cal_at(MON, 7), at_home=True)
    Workout.objects.create(started_at=_cal_at(MON, 18))
    assert cal.gym_day(MON, today=MON).state == "done"


def test_month_shows_a_house_sticker_on_the_gym_one(logged_in):
    _gym_event(MON)
    Workout.objects.create(name="Arms", started_at=_cal_at(MON, 19), at_home=True)
    Workout.objects.create(started_at=_cal_at(MON + timedelta(days=1), 19), at_home=True)
    page = logged_in.get(reverse("calendar:agenda") + "?month=2026-12").content.decode()
    # planned or not, the gym sticker stays and the house lands on it (Ben, 8 Dec)
    assert page.count("cal-homest") == 2
    assert page.count("is-planned has-home") == 2
    assert "is-home k-gym" not in page


def test_drawer_lists_the_home_session(logged_in):
    e = _gym_event(MON)
    Workout.objects.create(name="Arms", started_at=_cal_at(MON, 19), at_home=True)
    page = logged_in.get(reverse("calendar:event", args=[e.pk]) + "?drawer=1").content.decode()
    assert "cal-evgym is-home" in page and "Arms at home, 19:00" in page

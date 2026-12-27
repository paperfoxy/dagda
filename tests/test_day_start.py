"""Dagda's day starts at 5am by default (Settings can switch it back to midnight)."""

from datetime import date, datetime, time

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from agent.runner import _now_text
from dagda import days
from journal.models import Entry, Profile
from trackers.activity.models import Activity
from trackers.activity.tracker import ActivityTracker
from trackers.exercise import page
from trackers.exercise.models import Workout
from trackers.exercise.tracker import ExerciseTracker
from trackers.meals import services as meals
from trackers.meals.models import Meal
from trackers.meals.services import FoodValues
from trackers.meals.tracker import MealsTracker

pytestmark = pytest.mark.django_db

SAT = date(2026, 12, 5)
SUN = date(2026, 12, 6)


def _at(day, hour, minute=0):
    return timezone.make_aware(datetime(day.year, day.month, day.day, hour, minute))


@pytest.fixture(autouse=True)
def _egg():
    meals.save_food("Egg", FoodValues(basis="serving", kcal=78), estimate=False)


def _midnight_days(user):
    Profile.objects.create(user=user, day_starts_late=False)


def _ctx(entered, text="had 2 eggs, ran 5 km in 27 minutes"):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=entered)
    entry.refresh_from_db()
    return ToolContext(now=entered, entry=entry)


def _run(tracker, name, ctx, **arguments):
    tool = next(t for t in tracker.tools() if t.name == name)
    result = tool.handler(ctx, tool.args.model_validate(arguments))
    assert result.ok, result.message
    return result


def test_helpers_with_the_default_5am_start():
    assert days.start_hour() == 5
    assert days.day_of(_at(SUN, 1)) == SAT
    assert days.day_of(_at(SUN, 4, 59)) == SAT
    assert days.day_of(_at(SUN, 5)) == SUN
    assert days.today(_at(SUN, 2)) == SAT
    assert days.bounds(SAT) == (_at(SAT, 5), _at(SUN, 5))
    assert days.at_on(SAT, time(1, 30)) == _at(SUN, 1, 30)
    assert days.at_on(SAT, time(23)) == _at(SAT, 23)
    assert sorted([time(1), time(23), time(8)], key=days.sort_key) == [time(8), time(23), time(1)]


def test_helpers_with_midnight(user):
    _midnight_days(user)
    assert days.start_hour() == 0
    assert days.day_of(_at(SUN, 1)) == SUN
    assert days.bounds(SAT) == (_at(SAT, 0), _at(SUN, 0))
    assert days.at_on(SAT, time(1, 30)) == _at(SAT, 1, 30)


def test_a_1am_snack_counts_to_the_evening_before():
    _run(
        MealsTracker(),
        "log_meal",
        _ctx(_at(SAT, 19)),
        meal="dinner",
        items=[{"food": "Egg", "servings": 2}],
    )
    _run(MealsTracker(), "log_meal", _ctx(_at(SUN, 1)), items=[{"food": "Egg", "servings": 1}])
    snack = Meal.objects.get(meal_type="snack")
    assert (snack.date, snack.time) == (SAT, time(1))
    # The day page lists it last, after dinner.
    assert [m.meal_type for m in meals.day_totals(SAT).meals] == ["dinner", "snack"]
    assert not meals.day_totals(SUN).meals


def test_yesterday_at_1am_is_the_day_before_the_evening():
    _run(
        MealsTracker(),
        "log_meal",
        _ctx(_at(SUN, 1)),
        date="yesterday",
        items=[{"food": "Egg", "servings": 1}],
    )
    assert Meal.objects.get().date == date(2026, 12, 4)


def test_a_late_dinner_after_midnight_keeps_its_time():
    _run(
        MealsTracker(),
        "log_meal",
        _ctx(_at(SUN, 0, 30)),
        meal="dinner",
        items=[{"food": "Egg", "servings": 1}],
    )
    meal = Meal.objects.get()
    assert (meal.date, meal.meal_type, meal.time) == (SAT, "dinner", time(0, 30))


def test_snacks_either_side_of_midnight_are_one_snack():
    _run(MealsTracker(), "log_meal", _ctx(_at(SAT, 23, 50)), items=[{"food": "Egg", "servings": 1}])
    _run(MealsTracker(), "log_meal", _ctx(_at(SUN, 0, 10)), items=[{"food": "Egg", "servings": 1}])
    snack = Meal.objects.get()
    assert (snack.date, snack.time, snack.items.count()) == (SAT, time(23, 50), 2)


def test_with_midnight_days_a_1am_snack_is_the_new_day(user):
    _midnight_days(user)
    _run(MealsTracker(), "log_meal", _ctx(_at(SUN, 1)), items=[{"food": "Egg", "servings": 1}])
    assert Meal.objects.get().date == SUN


def test_a_late_workout_joins_the_evening_session_and_counts_to_that_day():
    tracker = ExerciseTracker()
    run = {"name": "Running", "sets": [{"distance_km": 5, "duration_minutes": 27}]}
    _run(tracker, "log_workout", _ctx(_at(SAT, 23, 30)), exercises=[run])
    _run(tracker, "log_workout", _ctx(_at(SUN, 0, 40)), exercises=[run])
    workout = Workout.objects.get()
    assert days.day_of(workout.started_at) == SAT
    grid = page.heatmap(SAT, page.week_start(SAT), page.categories())
    saturday = next(d for w in grid for d in w["days"] if d["date"] == SAT)
    assert saturday["slots"]


def test_a_start_time_after_midnight_on_a_named_day():
    tracker = ExerciseTracker()
    run = {"name": "Running", "sets": [{"distance_km": 5, "duration_minutes": 27}]}
    _run(
        tracker,
        "log_workout",
        _ctx(_at(SUN, 12)),
        date="yesterday",
        start_time="01:00",
        exercises=[run],
    )
    # Dates are Dagda days: 01:00 on Saturday's date is the small hours after Saturday
    # evening (brigit is told so; "last night at 1am" typed on Sunday is the same).
    assert timezone.localtime(Workout.objects.get().started_at) == _at(SUN, 1)


def test_out_and_about_after_midnight():
    _run(
        ActivityTracker(),
        "log_activity",
        _ctx(_at(SUN, 1), "walked home 30 minutes"),
        kind="walk",
        duration_minutes=30,
    )
    walk = Activity.objects.get()
    assert timezone.localtime(walk.started_at) == _at(SUN, 0, 30)
    assert walk.day == SAT


def test_brigit_is_told_it_is_still_the_day_before():
    text = _now_text(_at(SUN, 1))
    assert "Sunday 06 December 2026, 01:00" in text
    assert "today is still Saturday 05 December 2026" in text
    assert "still" not in _now_text(_at(SUN, 9))
    assert "before 05:00" in _now_text(_at(SUN, 9))


def test_settings_toggle(logged_in, user):
    page_html = logged_in.get(reverse("settings_section", args=["you"])).content.decode()
    assert 'name="day_starts_late" checked' in page_html
    logged_in.post(reverse("settings_section", args=["you"]), {"theme": "cassette"})  # unticked
    assert Profile.objects.get(user=user).day_starts_late is False
    assert days.start_hour() == 0
    logged_in.post(
        reverse("settings_section", args=["you"]), {"theme": "cassette", "day_starts_late": "on"}
    )
    assert days.start_hour() == 5


# --- dates from hand-edited URLs (review, 6 Dec) --------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "/gym/?week=0001-01-01",
        "/gym/?week=9999-12-31",
        "/activity/?week=0001-01-01",
        "/activity/?week=9999-12-31",
        "/activity/out/?week=0001-01-01",
        "/activity/out/?week=9999-12-31",
    ],
)
def test_far_off_weeks_fall_back_to_this_week(logged_in, url):
    assert logged_in.get(url).status_code == 200


@pytest.mark.parametrize("day", ["0001-01-01", "9999-12-31", "1899-12-31"])
def test_far_off_meal_days_are_not_found(logged_in, day):
    assert logged_in.get(f"/meals/day/{day}/").status_code == 404


def test_workout_history_refuses_far_off_dates(logged_in):
    response = logged_in.get("/gym/workouts/history/?week=0001-01-01&before=0001-01-01T00:00")
    assert response.status_code == 400
    response = logged_in.get("/gym/workouts/history/?week=2026-11-30&before=0001-01-01T00:00")
    assert response.status_code == 400


def test_parse_day():
    assert days.parse_day("2026-12-05") == date(2026, 12, 5)
    assert days.parse_day("") is None
    assert days.parse_day(None) is None
    assert days.parse_day("5 Dec") is None
    assert days.parse_day("0001-01-01") is None

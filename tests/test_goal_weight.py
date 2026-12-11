"""Phase 9 weight goal (0.9.3): target by a date, trend, pace, kcal suggestion."""

from datetime import date, datetime, timedelta

import pytest
from django.utils import timezone

from trackers.goals import progress, services, weight

pytestmark = pytest.mark.django_db

TODAY = date(2026, 12, 10)


def _at(d: date, hour: int = 8) -> datetime:
    return timezone.make_aware(datetime(d.year, d.month, d.day, hour, 0))


def _weigh(d: date, kg: float):
    from trackers.weight.models import WeighIn

    WeighIn.objects.create(measured_at=_at(d), weight_kg=kg)


def _losing(per_week: float = 0.5, weeks: int = 6, end: float = 85.0):
    for w in range(weeks + 1):
        _weigh(TODAY - timedelta(weeks=weeks - w), round(end + per_week * (weeks - w), 2))


def _eat(kcal: float, n: int = 28):
    from trackers.meals.models import Food, Meal, MealItem

    food = Food.objects.create(name="day of food", kcal=100, protein_g=5, carbs_g=10, fat_g=4)
    for i in range(1, n + 1):
        meal = Meal.objects.create(date=TODAY - timedelta(days=i), meal_type="dinner")
        MealItem.objects.create(meal=meal, food=food, grams=kcal)


def test_a_weight_goal_needs_a_weigh_in_and_a_later_date():
    with pytest.raises(ValueError):
        services.set_goal("weight", 80, due=TODAY + timedelta(weeks=10), from_day=TODAY)
    _weigh(TODAY, 85)
    with pytest.raises(ValueError):
        services.set_goal("weight", 80, due=TODAY, from_day=TODAY)


def test_setting_a_weight_goal_picks_the_way_and_keeps_the_start():
    _weigh(TODAY - timedelta(days=3), 85.4)
    _weigh(TODAY, 84.6)
    goal = services.set_goal("weight", 80, due=TODAY + timedelta(weeks=10), from_day=TODAY)
    assert (goal.direction, goal.period, goal.start_value) == ("at_most", "by", 85.0)
    up = services.set_goal("weight", 88, due=TODAY + timedelta(weeks=10), from_day=TODAY)
    assert up.direction == "at_least"
    assert services.goal_on("weight", TODAY).target == 88
    assert services.goal_on("weight", TODAY - timedelta(days=1)) is None


def test_rate_is_a_line_through_recent_weigh_ins():
    _losing(0.5)
    assert weight.rate_per_week(TODAY) == -0.5
    assert weight.trend_now(TODAY) == 85.5  # the 85, 85.5 and 86 kg of the last 20 days


def test_outlook_on_track_and_behind():
    _losing(0.5)
    goal = services.set_goal("weight", 83, due=TODAY + timedelta(weeks=8), from_day=TODAY)
    found = weight.outlook(goal, TODAY)
    assert found["state"] == "on_track" and found["rate"] == -0.5
    assert found["eta"] <= goal.due and found["needed"] < 0
    tight = services.set_goal("weight", 80, due=TODAY + timedelta(weeks=4), from_day=TODAY)
    assert weight.outlook(tight, TODAY)["state"] == "behind"
    assert any(a.text.startswith("Weight: behind for 80 kg") for a in progress.attention(TODAY))
    # weight goals aren't judged day by day
    assert {m.state for m in progress.marks("weight", TODAY - timedelta(days=3), TODAY, TODAY)} == {
        "blank"
    }


def test_outlook_reached_and_no_data():
    _weigh(TODAY, 85)
    goal = services.set_goal("weight", 84, due=TODAY + timedelta(weeks=4), from_day=TODAY)
    assert weight.outlook(goal, TODAY)["state"] == "no_data"
    _weigh(TODAY + timedelta(days=1), 83.5)
    _weigh(TODAY + timedelta(days=2), 83.5)
    assert weight.outlook(goal, TODAY + timedelta(days=2))["state"] == "reached"


def test_suggested_kcal_from_intake_and_weight_change():
    _losing(0.5)  # losing 0.5 kg a week on 2,200 kcal: upkeep about 2,750
    _eat(2200)
    goal = services.set_goal("weight", 81, due=TODAY + timedelta(weeks=8), from_day=TODAY)
    found = weight.suggested_kcal(goal, TODAY)
    assert found["days"] == 28 and found["intake"] == 2200
    assert found["upkeep"] == 2750
    # 85.5 to 81 in 8 weeks is 0.56 kg a week, about 620 kcal a day: 2,130 -> 2,150
    assert found["kcal"] == 2150 and found["needed"] == -0.56
    assert services.target("kcal", TODAY) == 2000  # never applied by itself


def test_no_suggestion_without_enough_meals():
    _losing(0.5)
    _eat(2200, n=10)
    goal = services.set_goal("weight", 81, due=TODAY + timedelta(weeks=8), from_day=TODAY)
    assert weight.suggested_kcal(goal, TODAY) is None


def test_stopping_a_goal():
    _weigh(TODAY, 85)
    services.set_goal("weight", 80, due=TODAY + timedelta(weeks=8), from_day=TODAY)
    services.stop_goal("weight", TODAY + timedelta(days=5))
    assert services.goal_on("weight", TODAY + timedelta(days=4)).target == 80
    assert services.goal_on("weight", TODAY + timedelta(days=5)) is None
    services.set_goal("water", 3000, from_day=TODAY)
    services.stop_goal("water", TODAY + timedelta(days=1))
    assert services.target("water", TODAY + timedelta(days=1)) == 2500

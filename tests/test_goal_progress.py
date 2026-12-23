"""Phase 9 progress (0.9.2): met / missed / open, tallies, streaks, rest days, attention."""

from datetime import date, datetime, timedelta

import pytest
from django.utils import timezone

from trackers.goals import progress, services

pytestmark = pytest.mark.django_db

MON = date(2026, 11, 30)
TODAY = date(2026, 12, 3)  # Thursday


def _at(d: date, hour: int = 12) -> datetime:
    return timezone.make_aware(datetime(d.year, d.month, d.day, hour, 0))


def _water(d: date, ml: int):
    from trackers.water.models import Drink

    Drink.objects.create(drunk_at=_at(d), ml=ml)


def _protein(d: date, grams: float):
    from trackers.meals.models import Food, Meal, MealItem

    food, _ = Food.objects.get_or_create(
        name="whey", defaults={"kcal": 400, "protein_g": 100, "carbs_g": 0, "fat_g": 0}
    )
    meal = Meal.objects.create(date=d, meal_type="snack")
    MealItem.objects.create(meal=meal, food=food, grams=grams)


def _gym(d: date):
    from trackers.exercise.models import ExerciseType, Set, Workout, WorkoutExercise

    ex, _ = ExerciseType.objects.get_or_create(key="squat", defaults={"name": "Squat"})
    w = Workout.objects.create(name="Legs", started_at=_at(d, 18), duration_seconds=3600)
    we = WorkoutExercise.objects.create(workout=w, exercise=ex, order=1)
    Set.objects.create(workout_exercise=we, order=1, weight_kg=80, reps=5)


def test_days_are_judged_once_over_and_today_stays_open():
    _water(MON, 3000)
    _water(MON + timedelta(days=1), 1000)
    _water(TODAY, 1000)
    states = [m.state for m in progress.marks("water", MON, MON + timedelta(days=6), TODAY)]
    # Mon met, Tue missed, Wed nothing logged = 0 ml = missed, Thu open, Fri-Sun future
    assert states == ["met", "missed", "missed", "open", "future", "future", "future"]


def test_at_least_is_met_early_but_at_most_stays_open_until_the_day_ends():
    _water(TODAY, 2600)
    _protein(TODAY, 50)
    assert progress.marks("water", TODAY, TODAY, TODAY)[0].state == "met"
    services.set_goal("kcal", 2000, from_day=MON)
    assert progress.marks("kcal", TODAY, TODAY, TODAY)[0].state == "open"


def test_blank_days_are_not_judged_for_meals_and_sleep():
    _protein(MON, 200)
    found = progress.marks("protein", MON, MON + timedelta(days=1), TODAY)
    assert [m.state for m in found] == ["met", "blank"]
    assert found[0].value == 200 and found[0].percent == 133
    assert {m.state for m in progress.marks("sleep", MON, MON + timedelta(days=2), TODAY)} == {
        "blank"
    }


def test_at_most_goals_and_the_gap():
    _protein(MON, 600)  # 2400 kcal
    _protein(MON + timedelta(days=1), 400)  # 1600 kcal
    mon, tue = progress.marks("kcal", MON, MON + timedelta(days=1), TODAY)
    assert (mon.state, mon.gap) == ("missed", 400)
    assert (tue.state, tue.gap) == ("met", 0)


def test_rest_days_are_skipped_and_keep_the_streak():
    for i in range(3):
        _protein(MON + timedelta(days=i), 200)
    services.set_rest(MON + timedelta(days=1))
    states = [m.state for m in progress.marks("protein", MON, MON + timedelta(days=2), TODAY)]
    assert states == ["met", "rest", "met"]
    assert progress.streaks("protein", TODAY) == {"current": 2, "best": 2}
    services.set_rest(MON + timedelta(days=1), False)
    assert (
        progress.marks("protein", MON + timedelta(days=1), MON + timedelta(days=1), TODAY)[0].state
        == "met"
    )


def test_streak_resets_on_a_miss_and_keeps_the_best():
    start = MON - timedelta(days=10)
    for i in range(5):
        _water(start + timedelta(days=i), 2600)
    # day 5 missed, then met from day 6 to yesterday (Wed)
    d = start + timedelta(days=6)
    while d < TODAY:
        _water(d, 2600)
        d += timedelta(days=1)
    assert progress.streaks("water", TODAY) == {"current": 7, "best": 7}
    # Mon 30 Nov already met by midday counts: 26-30 Nov
    assert progress.streaks("water", TODAY - timedelta(days=3)) == {"current": 5, "best": 5}
    assert progress.streaks("water", TODAY - timedelta(days=4)) == {"current": 4, "best": 5}


def test_weekly_tally_counts_only_judged_days():
    _water(MON, 2600)
    _water(MON + timedelta(days=1), 100)
    _water(MON + timedelta(days=2), 2600)
    assert progress.tally("water", MON, TODAY) == {"met": 2, "judged": 3}


def test_a_changed_goal_judges_each_day_by_its_own_goal():
    _water(MON, 2000)
    _water(MON + timedelta(days=1), 2000)
    services.set_goal("water", 2000, from_day=MON + timedelta(days=1))
    states = [m.state for m in progress.marks("water", MON, MON + timedelta(days=1), TODAY)]
    assert states == ["missed", "met"]


def test_week_goal_gym_visits():
    last_mon = MON - timedelta(weeks=1)
    for i in range(4):
        _gym(last_mon + timedelta(days=i))
    _gym(MON)
    past, this = progress.marks("gym_visits", last_mon, TODAY, TODAY)
    assert (past.day, past.value, past.state) == (last_mon, 4, "met")
    assert (this.day, this.value, this.state, this.gap) == (MON, 1, "open", 3)
    assert progress.streaks("gym_visits", TODAY)["best"] == 1


def test_attention_for_a_week_goal_running_out_of_days():
    _gym(MON)
    sat = MON + timedelta(days=5)  # 2 days left, 3 visits to go
    items = progress.attention(sat)
    gym = [a for a in items if a.text.startswith("Gym visits")]
    assert gym and gym[0].text == "Gym visits: 3 visits to go, 2 days left"
    assert gym[0].when == "today"
    assert not [a for a in progress.attention(MON) if a.text.startswith("Gym visits")]


def test_attention_for_a_daily_goal_missed_two_days_running():
    _water(MON, 100)
    _water(MON + timedelta(days=1), 100)
    texts = [a.text for a in progress.attention(MON + timedelta(days=2))]
    assert "Water: goal missed two days running" in texts
    assert "Protein: goal missed two days running" not in texts  # blank days aren't missed


def _sleep(d: date, hours: float):
    from trackers.sleep.models import Night

    woke = _at(d, 7)
    Night.objects.create(asleep_at=woke - timedelta(hours=hours), woke_at=woke)


def test_rest_days_still_judge_sleep_and_water():
    """Ben: rest days shouldn't affect the sleep goal (15 Dec) or water (23 Dec)."""
    _sleep(MON, 8)
    _sleep(MON + timedelta(days=1), 6)
    services.set_rest(MON + timedelta(days=1))
    states = [m.state for m in progress.marks("sleep", MON, MON + timedelta(days=1), TODAY)]
    assert states == ["met", "missed"]
    assert progress.streaks("sleep", TODAY)["current"] == 0
    _water(MON, 2600)
    states = [m.state for m in progress.marks("water", MON, MON + timedelta(days=1), TODAY)]
    assert states == ["met", "missed"]

"""Phase 9 core (0.9.1): dated goals and the metrics trackers offer."""

from datetime import date, datetime, timedelta
from importlib import import_module

import pytest
from django.apps import apps as django_apps
from django.utils import timezone

from journal.models import Profile, activity_goals, nutrition_targets, water_goal_ml
from trackers.goals import services
from trackers.goals.models import Goal

pytestmark = pytest.mark.django_db

MON = date(2026, 12, 7)


def _at(d: date, hour: int = 12) -> datetime:
    return timezone.make_aware(datetime(d.year, d.month, d.day, hour, 0))


def test_every_settings_goal_has_a_metric_with_its_old_default():
    found = services.metrics()
    defaults = {
        "kcal": 2000,
        "protein": 150,
        "carbs": 250,
        "fat": 70,
        "steps": 10000,
        "active_min": 30,
        "kcal_burned": 500,
        "gym_visits": 4,
        "water": 2500,
        "sleep": 8,
    }
    assert {k: found[k].default for k in defaults} == defaults
    assert set(services.SETTINGS_FIELDS.values()) == set(defaults)
    assert found["weight"].default is None and services.goal_on("weight") is None
    assert found["gym_visits"].period == "week"
    assert [k for k in ("kcal", "carbs", "fat", "protein") if found[k].direction == "at_most"] == [
        "kcal",
        "carbs",
        "fat",
    ]


def test_with_nothing_saved_the_defaults_hold():
    assert nutrition_targets() == {"kcal": 2000, "protein": 150, "carbs": 250, "fat": 70}
    assert activity_goals() == {"steps": 10000, "active": 30, "kcal": 500, "gym": 4}
    assert water_goal_ml() == 2500
    assert not Goal.objects.exists()


def test_a_change_holds_from_its_day_and_earlier_days_keep_theirs():
    services.set_goal("protein", 170, from_day=MON)
    assert services.target("protein", MON - timedelta(days=1)) == 150
    assert services.target("protein", MON) == 170
    services.set_goal("protein", 180, from_day=MON + timedelta(days=3))
    assert [(g.starts_on, g.ends_on, g.target) for g in services.history("protein")] == [
        (None, MON - timedelta(days=1), 150),
        (MON, MON + timedelta(days=2), 170),
        (MON + timedelta(days=3), None, 180),
    ]
    assert nutrition_targets(day=MON + timedelta(days=1))["protein"] == 170


def test_setting_the_same_goal_twice_or_on_the_same_day_keeps_one_row():
    services.set_goal("water", 3000, from_day=MON)
    services.set_goal("water", 3000, from_day=MON)
    services.set_goal("water", 2800, from_day=MON)
    rows = services.history("water")
    assert [(r.starts_on, r.target) for r in rows] == [(None, 2500), (MON, 2800)]


def test_unknown_metric_is_refused():
    with pytest.raises(ValueError):
        services.set_goal("happiness", 10)


def test_metric_values_per_day_and_week():
    from trackers.exercise.models import ExerciseType, Set, Workout, WorkoutExercise
    from trackers.meals.models import Food, Meal, MealItem
    from trackers.sleep.models import Night
    from trackers.water.models import Drink
    from trackers.weight.models import WeighIn

    egg = Food.objects.create(name="egg", kcal=150, protein_g=12, carbs_g=1, fat_g=10)
    meal = Meal.objects.create(date=MON, meal_type="breakfast")
    MealItem.objects.create(meal=meal, food=egg, grams=200)
    Drink.objects.create(drunk_at=_at(MON, 10), ml=500)
    Drink.objects.create(drunk_at=_at(MON, 15), ml=250)
    Night.objects.create(asleep_at=_at(MON - timedelta(days=1), 23), woke_at=_at(MON, 7))
    WeighIn.objects.create(measured_at=_at(MON, 8), weight_kg=84.2)
    ex = ExerciseType.objects.create(key="bench press", name="Bench Press")
    for d in (MON, MON + timedelta(days=2)):
        w = Workout.objects.create(name="Push", started_at=_at(d, 18), duration_seconds=3600)
        we = WorkoutExercise.objects.create(workout=w, exercise=ex, order=1)
        Set.objects.create(workout_exercise=we, order=1, weight_kg=60, reps=8)

    m = services.metrics()
    sun = MON + timedelta(days=6)
    assert m["protein"].values(MON, sun) == {MON: 24}
    assert m["kcal"].values(MON, sun) == {MON: 300}
    assert m["water"].values(MON, sun) == {MON: 750}
    assert m["sleep"].values(MON, sun) == {MON: 8}
    assert m["weight"].values(MON, sun) == {MON: 84.2}
    assert m["gym_visits"].values(MON + timedelta(days=3), MON + timedelta(days=3)) == {MON: 2}
    assert m["active_min"].values(MON, sun) == {MON: 60, MON + timedelta(days=2): 60}


def test_settings_keeps_working_and_saves_goals_from_today(logged_in, user):
    from dagda import days

    logged_in.post("/settings/", {"kcal_target": "2300", "gym_visits_goal": "3"})
    today = days.today()
    assert services.goal_on("kcal").starts_on == today
    assert services.target("kcal", today - timedelta(days=1)) == 2000
    assert activity_goals()["gym"] == 3
    html = logged_in.get("/settings/").content.decode()
    assert 'name="kcal_target" value="2300"' in html
    assert 'name="sleep_goal_h" value="8' in html
    assert Profile.objects.filter(user=user).exists()


def test_migration_copies_profile_numbers_into_goals(user):
    migration = import_module("trackers.goals.migrations.0002_from_profile")

    class OldProfile:  # what journal.Profile held before 0027
        updated_at = timezone.now()
        kcal_target, protein_target_g, carbs_target_g, fat_target_g = 2400, 180, 260, 80
        steps_goal, active_min_goal, kcal_burned_goal, gym_visits_goal = 9000, 45, 600, 3
        water_goal_ml, sleep_goal_h = 3000, 7.5

    class FakeProfiles:
        objects = type(
            "M", (), {"order_by": lambda self, *a: type("Q", (), {"first": lambda s: OldProfile})()}
        )()

    class Apps:
        def get_model(self, app, name):
            return FakeProfiles if name == "Profile" else django_apps.get_model(app, name)

    migration.forwards(Apps(), None)
    assert nutrition_targets() == {"kcal": 2400, "protein": 180, "carbs": 260, "fat": 80}
    assert activity_goals() == {"steps": 9000, "active": 45, "kcal": 600, "gym": 3}
    assert services.target("sleep") == 7.5 and water_goal_ml() == 3000
    assert all(g.starts_on is None and g.ends_on is None for g in Goal.objects.all())
    assert services.goal_on("kcal").direction == "at_most"

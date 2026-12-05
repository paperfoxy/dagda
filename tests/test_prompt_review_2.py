"""Fixes from the second prompt review: entry-time workouts, clearer nutrition
rules, fibre that can be unknown and tidier schemas."""

import json
from datetime import datetime, timedelta

import pytest
from django.utils import timezone

from agent.contract import ToolContext
from agent.registry import registry
from journal.models import Entry
from trackers.exercise.models import Workout
from trackers.exercise.tracker import ExerciseTracker
from trackers.meals import services
from trackers.meals.models import Food
from trackers.meals.services import FoodValues, ItemData
from trackers.meals.tracker import MealsTracker

pytestmark = pytest.mark.django_db


def _entry_at(hour, minute=0, day=3):
    entered = timezone.make_aware(datetime(2026, 12, day, hour, minute))
    entry = Entry.objects.create(text="test, 3x5 at 60")
    Entry.objects.filter(pk=entry.pk).update(created_at=entered)
    entry.refresh_from_db()
    return entry, entered


def _log_workout(entry, entered, **arguments):
    tool = next(t for t in ExerciseTracker().tools() if t.name == "log_workout")
    # The job runs two hours after the entry was typed; the entry's time counts.
    ctx = ToolContext(now=entered + timedelta(hours=2), entry=entry)
    result = tool.handler(ctx, tool.args.model_validate(arguments))
    assert result.ok, result.message
    return Workout.objects.get(pk=result.data["workout_id"])


BENCH = [{"name": "Bench Press", "sets": [{"reps": 8, "weight_kg": 60}]}]


def test_workout_without_a_time_just_finished():
    entry, entered = _entry_at(18, 30)
    workout = _log_workout(entry, entered, exercises=BENCH, duration_minutes=45)
    assert timezone.localtime(workout.started_at).strftime("%d %H:%M") == "03 17:45"
    entry, entered = _entry_at(7, 10)
    workout = _log_workout(entry, entered, exercises=BENCH, new_session=True)
    assert timezone.localtime(workout.started_at).strftime("%d %H:%M") == "03 07:10"


def test_stated_workout_time_and_late_jobs():
    entry, entered = _entry_at(18, 30)
    stated = _log_workout(entry, entered, exercises=BENCH, start_time="06:00")
    assert timezone.localtime(stated.started_at).strftime("%H:%M") == "06:00"
    # Typed at 23:30, run after midnight: still the 3rd.
    entry, entered = _entry_at(23, 30)
    late = _log_workout(entry, entered, exercises=BENCH, new_session=True)
    assert timezone.localtime(late.started_at).strftime("%d %H:%M") == "03 23:30"


def test_fibre_can_be_unknown():
    oats, _ = services.save_food(
        "Oats", FoodValues(kcal=380, protein_g=13, carbs_g=60, fat_g=7), estimate=True
    )
    assert oats.fibre_g is None and oats.values.fibre_g == 0
    bran, _ = services.save_food(
        "Bran", FoodValues(kcal=200, protein_g=15, carbs_g=60, fat_g=5, fibre_g=40), estimate=False
    )
    mix, _ = services.save_recipe("Mix", [ItemData("Oats", grams=50), ItemData("Bran", grams=50)])
    assert mix.fibre_g is None
    only_bran, _ = services.save_recipe("Bran bowl", [ItemData("Bran", grams=100)])
    assert only_bran.fibre_g == pytest.approx(40)


def test_nutrition_fields_say_what_they_are_per():
    specs = json.dumps(registry.tool_specs("meals", "change"))
    assert "exclusiveMinimum" not in specs
    log = next(
        s for s in registry.tool_specs("meals", "change") if s["function"]["name"] == "log_meal"
    )
    nutrition = log["function"]["parameters"]["$defs"]["NutritionArgs"]["properties"]
    assert "not the portion" in nutrition["kcal"]["description"]
    assert "Only if known" in nutrition["fibre_g"]["description"]


def test_guidance_covers_amounts_recipes_and_snacks():
    meals = MealsTracker().guidance_for("change")
    assert "never for the amount eaten" in meals
    assert "call ask_user for the portion" in meals
    assert "A saved recipe is logged like any food" in meals
    assert "within 30 minutes" in meals
    exercise = ExerciseTracker().guidance_for("change")
    assert "Leave it blank" in exercise or "find_workouts" in exercise


def test_context_names_most_used_lists():
    services.save_food(
        "Oats", FoodValues(kcal=380, protein_g=13, carbs_g=60, fat_g=7), estimate=True
    )
    ctx = ToolContext(now=timezone.now())
    assert "Most used foods (find_foods finds others)" in MealsTracker().context(ctx)
    assert Food.objects.count() == 1

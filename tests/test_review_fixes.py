"""Fixes from the 5 Dec code and prompt review (0.4.32)."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.amounts import has_amount
from agent.contract import ToolContext
from dagda import days
from journal.models import Entry
from trackers.exercise import services as exercise
from trackers.exercise.tracker import ExerciseTracker
from trackers.meals import services
from trackers.meals.models import Food, Meal
from trackers.meals.services import FoodValues, ItemData
from trackers.meals.tracker import MealsTracker

pytestmark = pytest.mark.django_db


def _tool(tracker, name):
    return next(t for t in tracker.tools() if t.name == name)


def _run(tracker, tool_name, ctx, /, **arguments):
    tool = _tool(tracker, tool_name)
    return tool.handler(ctx, tool.args.model_validate(arguments))


def _oats_logged_by_serving():
    services.save_food("Oats", FoodValues(kcal=380, serving_grams=40), estimate=False)
    services.log_meal(
        day=date.today(), meal_type="breakfast", items=[ItemData(food="Oats", servings=1)]
    )
    return Food.objects.get(name="Oats")


# --- H1: a food change can't leave logged amounts unmeasurable ------------------


def test_food_edit_refuses_dropping_a_serving_weight_still_in_use(logged_in):
    oats = _oats_logged_by_serving()
    form = {
        "name": "Oats",
        "basis": "100g",
        "serving_label": "",
        "serving_grams": "",
        "kcal": "380",
        "protein_g": "13",
        "carbs_g": "60",
        "fat_g": "7",
        "fibre_g": "",
    }
    page = logged_in.post(reverse("meals:food_edit", args=[oats.pk]), form)
    assert page.status_code == 200
    assert "is logged as 1 serving(s)" in page.content.decode()
    oats.refresh_from_db()
    assert oats.serving_grams == 40
    assert logged_in.get(reverse("meals:today")).status_code == 200


def test_save_food_refuses_values_that_break_logged_meals():
    _oats_logged_by_serving()
    with pytest.raises(ValueError, match="is logged as 1 serving"):
        services.save_food("Oats", FoodValues(kcal=380), estimate=True)
    assert Food.objects.get(name="Oats").serving_grams == 40


# --- H2 and L7: recipe edit adds a per-serving food in servings ------------------


def test_recipe_edit_adds_a_per_serving_food_in_servings(logged_in):
    services.save_food("Rice", FoodValues(kcal=130), estimate=False)
    egg, _ = services.save_food(
        "Egg", FoodValues(basis="serving", kcal=70, serving_label="1 egg"), estimate=False
    )
    recipe, _ = services.save_recipe("Bowl", [ItemData(food="Rice", grams=200)])
    rice = recipe.ingredients.get()
    url = reverse("meals:recipe_edit", args=[recipe.pk])
    form = {f"amount-{rice.pk}": "200", "add_food-0": str(egg.pk), "add_amount-0": "2"}
    assert logged_in.post(url, form).status_code == 302
    row = recipe.ingredients.get(food=egg)
    assert (row.servings, row.grams) == (2, None)
    # The same food again joins its row instead of adding a second one.
    form = {
        f"amount-{rice.pk}": "200",
        f"amount-{row.pk}": "2",
        "add_food-0": str(egg.pk),
        "add_amount-0": "1",
    }
    logged_in.post(url, form)
    assert recipe.ingredients.get(food=egg).servings == 3


def test_food_search_gives_the_amount_unit(logged_in):
    services.save_food("Egg", FoodValues(basis="serving", kcal=70), estimate=False)
    services.save_food("Rice", FoodValues(kcal=130), estimate=False)
    found = logged_in.get(reverse("meals:food_search")).json()["results"]
    assert {f["name"]: f["unit"] for f in found} == {"Egg": "×", "Rice": "g"}


# --- M6: times and dates are not amounts ---------------------------------------


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("pasta for dinner at 19:30", False),
        ("pasta at 7pm", False),
        ("pasta on 2026-12-01", False),
        ("pasta on the 3rd", False),
        ("250g pasta", True),
        ("3/4 of a pizza", True),
        ("bench 3x8 at 60", True),
    ],
)
def test_has_amount_ignores_times_and_dates(text, amount):
    assert has_amount(text) is amount


def test_log_meal_refuses_a_guessed_weight_when_the_only_number_is_a_time():
    entry = Entry.objects.create(text="pasta for dinner at 19:30")
    ctx = ToolContext(now=timezone.localtime(), entry=entry)
    result = _run(
        MealsTracker(),
        "log_meal",
        ctx,
        meal="dinner",
        items=[
            {
                "food": "Pasta",
                "grams": 250,
                "new_food": {
                    "basis": "100g",
                    "kcal": 150,
                    "protein_g": 5,
                    "carbs_g": 30,
                    "fat_g": 1,
                },
            }
        ],
    )
    assert not result.ok and "no amount for Pasta" in result.message


# --- M7: day words come from the day the entry was typed -------------------------


def test_find_meals_reads_yesterday_from_the_entry_day():
    typed = timezone.make_aware(datetime(2026, 12, 1, 21, 0))
    entry = Entry.objects.create(text="delete yesterday's breakfast")
    Entry.objects.filter(pk=entry.pk).update(created_at=typed)
    entry.refresh_from_db()
    services.save_food("Toast", FoodValues(basis="serving", kcal=80), estimate=False)
    services.log_meal(day=date(2026, 11, 30), meal_type="breakfast", items=[ItemData(food="Toast")])
    # The task runs three days later (a re-run): "yesterday" is still 30 Nov.
    ctx = ToolContext(now=typed + timedelta(days=3), entry=entry)
    assert ctx.today == date(2026, 12, 1)
    result = _run(MealsTracker(), "find_meals", ctx, date="yesterday")
    assert result.data["meals"] and "30 Nov" in result.data["day_totals"][0]


# --- M8: exercise refuses numbers nobody gave --------------------------------------


def test_log_workout_refuses_sets_when_no_number_was_given():
    entry = Entry.objects.create(text="did bench this morning")
    ctx = ToolContext(now=timezone.localtime(), entry=entry)
    sets = [{"name": "Bench Press", "sets": [{"reps": 8, "weight_kg": 60}]}]
    result = _run(ExerciseTracker(), "log_workout", ctx, exercises=sets)
    assert not result.ok and "ask_user" in result.message
    entry.text = "did bench this morning, 3x8 at 60"
    entry.save()
    assert _run(ExerciseTracker(), "log_workout", ctx, exercises=sets).ok


def test_exercise_rules_ask_for_the_session_length():
    guidance = ExerciseTracker().guidance_for("change")
    assert "how long the whole session took" in guidance
    assert "duration_minutes" in guidance


# --- M9: names match word by word ------------------------------------------------


def test_find_workouts_matches_part_of_an_exercise_name():
    exercise.log_workout(
        day=date.today(),
        exercises=[("Bench Press (Barbell)", [exercise.SetData(reps=8, weight_kg=60)])],
        duration_seconds=50 * 60,
    )
    ctx = ToolContext(now=timezone.localtime())
    result = _run(ExerciseTracker(), "find_workouts", ctx, exercise="bench", days=90)
    assert result.data["workouts"] and ", 50 min:" in result.data["workouts"][0]


def test_find_foods_matches_words_in_any_order():
    services.save_food("Cooked chicken breast", FoodValues(kcal=165), estimate=False)
    ctx = ToolContext(now=timezone.localtime())
    result = _run(MealsTracker(), "find_foods", ctx, name="chicken breast cooked")
    assert result.data["foods"][0].startswith("Cooked chicken breast")


# --- L9 and L10: dishes and meals stay one of a kind -----------------------------


def test_extra_food_listed_before_its_recipe_joins_the_recipe_dish():
    services.save_food("Rice", FoodValues(kcal=130), estimate=False)
    services.save_food("Honey", FoodValues(kcal=300), estimate=False)
    services.save_recipe("Rice bowl", [ItemData(food="Rice", grams=200)])
    meal, _ = services.log_meal(
        day=date.today(),
        meal_type="lunch",
        items=[
            ItemData(food="Honey", grams=10, dish="Rice bowl"),
            ItemData(food="Rice bowl", servings=1),
        ],
    )
    assert meal.dishes.count() == 1


def test_moving_a_breakfast_onto_a_day_with_one_merges_them():
    services.save_food("Toast", FoodValues(basis="serving", kcal=80), estimate=False)
    today = days.today()
    first, _ = services.log_meal(day=today, meal_type="breakfast", items=[ItemData(food="Toast")])
    other, _ = services.log_meal(
        day=today - timedelta(days=1), meal_type="breakfast", items=[ItemData(food="Toast")]
    )
    ctx = ToolContext(now=timezone.localtime())
    result = _run(MealsTracker(), "update_meal", ctx, meal_id=other.pk, date="today")
    assert result.ok and result.data["meal_id"] == first.pk
    assert Meal.objects.count() == 1 and first.items.count() == 2
    result = _run(MealsTracker(), "update_meal", ctx, meal_id=first.pk, time="")
    first.refresh_from_db()
    assert first.time is None


# --- prompt wording ----------------------------------------------------------------


def test_meal_rules_cover_the_estimate_answer_and_branded_items():
    guidance = MealsTracker().guidance_for("change")
    assert '"Saved recipes" in the tracker context' in guidance
    assert 'or answer "Use your best estimate", log the recipe by name' in guidance
    assert "a can of cola" in guidance
    assert "that is not known yet, do not estimate its nutrition" in guidance

"""Meals and cooking move stock (Phase 8.2, Ben's 9 Dec answer to question 3)."""

from datetime import date, datetime, time

import pytest
from django.db import connection
from django.utils import timezone

from agent.contract import ToolContext
from journal.models import Entry
from trackers.meals import services as meals
from trackers.meals.models import Food, Meal
from trackers.meals.services import FoodValues, ItemData
from trackers.meals.tracker import MealsTracker
from trackers.stock import services
from trackers.stock.models import Move, Section, StockItem

pytestmark = pytest.mark.django_db

DAY = date(2026, 12, 9)
NOW = datetime(2026, 12, 9, 18, 0)


def _commit():
    """Meal moves are rebuilt once a change is saved (on commit). Tests run inside one
    transaction, so this runs the callbacks waiting so far, as a commit would."""
    while connection.run_on_commit:
        _, callback, *_ = connection.run_on_commit.pop(0)
        callback()


def _food(name, **values):
    values = {"kcal": 100, "protein_g": 10, "carbs_g": 10, "fat_g": 2, **values}
    food, _ = meals.save_food(name, FoodValues(**values), estimate=False)
    return food


def _stock(name, food, amount, unit="g", **extra):
    item = StockItem.objects.create(
        name=name, unit=unit, food=food, section=Section.objects.get(name="Cupboard"), **extra
    )
    services.add_move(item, Move.Kind.CHECKED, amount, timezone.make_aware(datetime(2026, 12, 1)))
    return item


def _ctx(text):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=timezone.make_aware(NOW))
    entry.refresh_from_db()
    return ToolContext(now=timezone.make_aware(NOW), entry=entry)


def _run(tool_name, ctx, **arguments):
    tool = next(t for t in MealsTracker().tools() if t.name == tool_name)
    return tool.handler(ctx, tool.args.model_validate(arguments))


@pytest.fixture
def kitchen():
    mince = _food("Beef mince")
    tomatoes = _food("Chopped tomatoes", basis="serving", serving_label="1 tin", serving_grams=400)
    egg = _food("Egg", basis="serving", serving_label="1 egg", serving_grams=60)
    return {
        "mince": _stock("beef mince", mince, 1000),
        "tomatoes": _stock("chopped tomatoes", tomatoes, 4, unit="count", pack_label="tin"),
        "egg": _stock("egg", egg, 6, unit="count"),
    }


def _have(item):
    _commit()
    return services.level(item)


def test_a_meal_takes_its_stocked_foods_out(kitchen):
    meal, _ = meals.log_meal(
        day=DAY,
        meal_type="breakfast",
        at=time(8),
        items=[ItemData("Egg", servings=2), ItemData("Beef mince", grams=150)],
    )
    assert _have(kitchen["egg"]) == 4
    assert _have(kitchen["mince"]) == 850
    _commit()
    assert Move.objects.filter(meal=meal).count() == 2


def test_eggs_by_weight_count_as_eggs(kitchen):
    meals.log_meal(day=DAY, meal_type="breakfast", at=time(8), items=[ItemData("Egg", grams=120)])
    assert _have(kitchen["egg"]) == 4


def test_editing_and_deleting_the_meal_keeps_stock_in_step(kitchen):
    meal, _ = meals.log_meal(
        day=DAY, meal_type="lunch", at=time(13), items=[ItemData("Beef mince", grams=200)]
    )
    item = meal.items.get()
    item.grams = 300
    item.save()
    assert _have(kitchen["mince"]) == 700
    item.delete()
    assert _have(kitchen["mince"]) == 1000
    meals.log_meal(day=DAY, meal_type="lunch", at=time(13), items=[ItemData("Egg", servings=1)])
    Meal.objects.all().delete()
    assert _have(kitchen["egg"]) == 6 and not Move.objects.filter(meal__isnull=False).exists()


def test_meals_eaten_out_take_nothing(kitchen):
    ctx = _ctx("egg at the cafe")
    r = _run("log_meal", ctx, items=[{"food": "Egg", "servings": 1}], away=True, meal="dinner")
    assert r.ok
    assert _have(kitchen["egg"]) == 6


def test_undoing_the_entry_puts_food_back(kitchen):
    ctx = _ctx("had 2 eggs")
    _run("log_meal", ctx, items=[{"food": "Egg", "servings": 2}])
    assert _have(kitchen["egg"]) == 4
    MealsTracker().undo_entry(ctx.entry)
    assert _have(kitchen["egg"]) == 6


def test_batch_cooking_moves_ingredients_out_and_portions_in(kitchen):
    ctx = _ctx("made a pot of chilli with 500g mince and 2 tins of tomatoes, 4 portions")
    r = _run(
        "cook_batch",
        ctx,
        name="Chilli",
        portions=4,
        ingredients=[
            {"food": "Beef mince", "grams": 500},
            {"food": "Chopped tomatoes", "servings": 2},
        ],
    )
    assert r.ok, r.message
    chilli = Food.objects.get(key="chilli")
    assert chilli.is_recipe and chilli.recipe_servings == 4
    pot = StockItem.objects.get(food=chilli)
    assert pot.unit == "count" and pot.pack_label == "portion"
    assert _have(pot) == 4
    assert _have(kitchen["mince"]) == 500
    assert _have(kitchen["tomatoes"]) == 2

    # Eating it later takes a portion, not the ingredients again.
    _run(
        "log_meal",
        _ctx("chilli for tea"),
        items=[{"food": "Chilli", "servings": 1}],
        meal="dinner",
        time="20:00",
    )
    assert _have(pot) == 3
    assert _have(kitchen["mince"]) == 500

    # Undoing the cooking takes the portions and ingredients back, and the meal then
    # eats fresh ingredients instead (nothing was cooked before it).
    MealsTracker().undo_entry(ctx.entry)
    from trackers.stock.tracker import StockTracker

    StockTracker().undo_entry(ctx.entry)
    for meal in Meal.objects.all():
        meal.save()  # any change to the meal rebuilds its moves
    assert _have(pot) == 0
    assert _have(kitchen["mince"]) == 1000 - 125


def test_batch_from_a_saved_recipe(kitchen):
    meals.save_recipe(
        "Chilli",
        [ItemData("Beef mince", grams=500), ItemData("Chopped tomatoes", servings=2)],
        servings=4,
    )
    r = _run("cook_batch", _ctx("made the chilli"), name="Chilli")
    assert r.ok, r.message
    assert _have(StockItem.objects.get(food__key="chilli")) == 4
    assert _have(kitchen["tomatoes"]) == 2


def test_batch_needs_typed_portions_or_a_recipe():
    r = _run("cook_batch", _ctx("made curry"), name="Curry", portions=4)
    assert not r.ok and "ask_user" in r.message
    r = _run("cook_batch", _ctx("made curry, 4 portions"), name="Curry", portions=4)
    assert not r.ok and "No saved recipe" in r.message


def test_a_dish_eaten_fresh_takes_its_ingredients(kitchen):
    meals.save_recipe("Chilli", [ItemData("Beef mince", grams=400)], servings=4)
    _run("log_meal", _ctx("chilli"), items=[{"food": "Chilli", "servings": 1}], meal="dinner")
    assert _have(kitchen["mince"]) == 900

"""Dishes: foods eaten together as one thing at a meal, and recipes logged as a
dish with a copy of their ingredients."""

from datetime import date, datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from trackers.meals import services
from trackers.meals.models import Dish, Meal, MealItem
from trackers.meals.services import FoodValues, ItemData
from trackers.meals.tracker import FindMealsArgs, MealsTracker, _find_meals

pytestmark = pytest.mark.django_db

DAY = date(2026, 12, 3)


def _food(name, basis="100g", **values):
    values = {"kcal": 100, "protein_g": 1, "carbs_g": 1, "fat_g": 1, **values}
    food, _ = services.save_food(name, FoodValues(basis=basis, **values), estimate=False)
    return food


def _porridge_breakfast():
    for name in ("Oats", "Milk", "Berries"):
        _food(name)
    _food("Banana", basis="serving", serving_label="1 medium banana", kcal=105)
    meal, _ = services.log_meal(
        day=DAY,
        meal_type="breakfast",
        items=[
            ItemData("oats", grams=50, dish="Porridge"),
            ItemData("milk", grams=200, dish="Porridge"),
            ItemData("berries", grams=80, dish="Porridge"),
            ItemData("banana", servings=1),
        ],
    )
    return meal


def test_items_with_a_dish_are_grouped_and_others_stay_loose():
    meal = _porridge_breakfast()
    dish = Dish.objects.get()
    assert dish.name == "Porridge" and dish.items.count() == 3
    assert MealItem.objects.get(food__name="Banana").dish is None
    groups = meal.groups()
    assert [g.dish.name if g.dish else None for g in groups] == ["Porridge", None]
    assert groups[0].nutrition().kcal == pytest.approx(330)
    assert meal.nutrition().kcal == pytest.approx(435)
    text = services.describe_meal(meal)
    assert "Porridge [50 g Oats, 200 g Milk, 80 g Berries] (330 kcal" in text
    assert "; 1 medium banana (105 kcal" in text


def test_more_food_for_a_dish_joins_it():
    meal = _porridge_breakfast()
    _food("Honey")
    services.log_meal(
        day=DAY, meal_type="breakfast", items=[ItemData("honey", grams=10, dish="porridge")]
    )
    assert Dish.objects.count() == 1
    assert meal.dishes.get().items.count() == 4


def _chilli():
    _food("Mince", kcal=250)
    _food("Beans", kcal=80)
    recipe, _ = services.save_recipe(
        "Chilli", [ItemData("mince", grams=500), ItemData("beans", grams=400)], servings=4
    )
    return recipe


def test_a_recipe_is_logged_as_a_dish_with_a_scaled_copy_of_its_ingredients():
    recipe = _chilli()
    meal, _ = services.log_meal(day=DAY, meal_type="dinner", items=[ItemData("chilli", servings=1)])
    dish = meal.dishes.get()
    assert dish.recipe == recipe and dish.portion == pytest.approx(0.25)
    assert {(i.food.name, i.grams) for i in dish.items.all()} == {
        ("Mince", 125),
        ("Beans", 100),
    }
    # The copy is the meal's own: changing the recipe doesn't rewrite it.
    services.save_recipe("Chilli", [ItemData("mince", grams=1000)], servings=4)
    assert dish.items.count() == 2
    assert meal.nutrition().kcal == pytest.approx(392.5)


def test_a_recipe_portion_by_weight():
    _chilli()  # 900 g in all
    meal, _ = services.log_meal(day=DAY, meal_type="dinner", items=[ItemData("chilli", grams=450)])
    assert meal.dishes.get().portion == pytest.approx(0.5)
    assert meal.items.get(food__name="Mince").grams == 250


def test_change_and_remove_inside_a_dish():
    meal = _porridge_breakfast()
    services.log_meal(day=DAY, meal_type="breakfast", items=[ItemData("milk", grams=30)])
    with pytest.raises(ValueError, match="more than one place"):
        services.remove_item(meal, "milk")
    services.set_item_amount(meal, "milk", grams=250, dish="Porridge")
    assert meal.dishes.get().items.get(food__name="Milk").grams == 250
    services.remove_item(meal, "milk", dish="porridge")
    assert MealItem.objects.filter(food__name="Milk").count() == 1
    for food in ("oats", "berries"):
        services.remove_item(meal, food)
    assert not Dish.objects.exists()  # an empty dish goes too


def test_remove_a_whole_dish():
    meal = _porridge_breakfast()
    with pytest.raises(ValueError, match="Its dishes: Porridge"):
        services.remove_dish(meal, "rice bowl")
    assert not services.remove_dish(meal, "porridge")
    assert list(meal.items.values_list("food__name", flat=True)) == ["Banana"]


def test_find_meals_lists_earlier_versions_of_a_dish():
    _porridge_breakfast()
    ctx = ToolContext(now=timezone.make_aware(datetime(2026, 12, 4, 9, 0)))
    result = _find_meals(ctx, FindMealsArgs(food="porridge", days=90))
    assert result.data["earlier_dishes"] == [
        "Porridge (Thu 03 Dec): 50 g Oats, 200 g Milk, 80 g Berries"
    ]
    assert len(result.data["meals"]) == 1


def test_only_log_meal_items_take_a_dish():
    specs = {t.name: t for t in MealsTracker().tools()}
    log_items = specs["log_meal"].args.model_json_schema()["$defs"]["MealItemArgs"]
    assert "dish" in log_items["properties"]
    recipe_items = specs["save_recipe"].args.model_json_schema()["$defs"]["ItemArgs"]
    assert "dish" not in recipe_items["properties"]
    assert "remove_dish" in specs


def test_day_page_shows_dishes_with_their_foods(client, django_user_model):
    _porridge_breakfast()
    user = django_user_model.objects.create_user("ben", password="x")
    client.force_login(user)
    page = client.get(reverse("meals:day", args=[DAY.isoformat()])).content.decode()
    assert '<tr class="dish-row">' in page and "<strong>Porridge</strong>" in page
    assert page.count('class="dish-item"') == 3
    assert Meal.objects.count() == 1


def test_move_items_between_dishes_and_rename_a_dish():
    meal = _porridge_breakfast()
    services.set_item_amount(meal, "banana", to_dish="Porridge")
    assert meal.dishes.get().items.count() == 4
    services.set_item_amount(meal, "berries", dish="porridge", to_dish="")
    assert MealItem.objects.get(food__name="Berries").dish is None
    services.rename_dish(meal, "porridge", "Overnight oats")
    assert meal.dishes.get().name == "Overnight oats"
    for food in ("oats", "milk", "banana"):
        services.set_item_amount(meal, food, to_dish="")
    assert not Dish.objects.exists()  # the emptied dish goes


def test_find_meals_lists_earlier_amounts_of_a_food():
    _porridge_breakfast()
    ctx = ToolContext(now=timezone.make_aware(datetime(2026, 12, 4, 9, 0)))
    result = _find_meals(ctx, FindMealsArgs(food="oats", days=90))
    assert result.data["earlier_amounts"] == ["50 g Oats (Thu 03 Dec)"]


def test_raw_foods_are_marked_and_only_they_take_a_cooked_weight():
    from trackers.meals.tracker import _food_line

    _food("Cooked rice", kcal=130)
    with pytest.raises(ValueError, match="not saved as a raw or dry food"):
        services.log_meal(
            day=DAY,
            meal_type="dinner",
            items=[ItemData("cooked rice", grams=75, cooked_grams=225)],
        )
    dry, _ = services.save_food("Dry penne", FoodValues(kcal=350, raw=True), estimate=False)
    assert "per 100 g raw or dry" in _food_line(dry)


def test_recipe_ingredients_have_no_cooked_weight_or_dish():
    specs = {t.name: t for t in MealsTracker().tools()}
    fields = specs["save_recipe"].args.model_json_schema()["$defs"]["ItemArgs"]["properties"]
    assert "cooked_grams" not in fields and "dish" not in fields
    assert "rename_dish" in specs

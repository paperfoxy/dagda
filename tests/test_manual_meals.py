"""Making foods, recipes and meals by hand, without brigit (Ben, 8 Dec)."""

from datetime import date

import pytest
from django.urls import reverse

from journal.models import Entry
from trackers.meals import services
from trackers.meals.models import Dish, Food, Meal, MealItem, RecipeItem

pytestmark = pytest.mark.django_db

DAY = date(2026, 12, 3)


def _food(name, **kw):
    values = {"kcal": 100, "protein_g": 10, "carbs_g": 10, "fat_g": 2, **kw}
    return Food.objects.create(name=name, **values)


@pytest.fixture
def chilli():
    mince, beans = _food("Mince"), _food("Beans")
    recipe = Food.objects.create(name="Chilli", is_recipe=True, recipe_servings=4)
    RecipeItem.objects.create(recipe=recipe, food=mince, grams=500)
    RecipeItem.objects.create(recipe=recipe, food=beans, grams=400)
    services.recompute_recipe(recipe)
    return recipe


def test_new_food_typed_in_is_checked(logged_in):
    r = logged_in.post(
        reverse("meals:food_new"),
        {
            "name": "Skyr",
            "basis": "100g",
            "kcal": "63",
            "protein_g": "11",
            "carbs_g": "4",
            "fat_g": "0.2",
            "how": "save",
        },
    )
    skyr = Food.objects.get(name="Skyr")
    assert r.status_code == 302 and r.url == reverse("meals:food", args=[skyr.pk])
    assert skyr.kcal == 63 and not skyr.is_estimate


def test_new_food_left_to_brigit_is_queued_and_to_check(logged_in):
    logged_in.post(
        reverse("meals:food_new"), {"name": "Kimchi", "basis": "100g", "how": "estimate"}
    )
    kimchi = Food.objects.get(name="Kimchi")
    assert kimchi.is_estimate and kimchi.kcal == 0
    assert "Kimchi" in Entry.objects.latest("created_at").text


def test_new_food_page_and_list_key(logged_in):
    assert logged_in.get(reverse("meals:food_new")).status_code == 200
    assert reverse("meals:food_new") in logged_in.get(reverse("meals:food_list")).content.decode()


def test_new_recipe_goes_to_its_edit_page(logged_in):
    r = logged_in.post(reverse("meals:recipe_new"), {"name": "Dal", "servings": "3"})
    dal = Food.objects.get(name="Dal")
    assert dal.is_recipe and dal.recipe_servings == 3
    assert r.url == reverse("meals:recipe_edit", args=[dal.pk])
    assert logged_in.get(r.url).status_code == 200
    # A taken name is refused.
    logged_in.post(reverse("meals:recipe_new"), {"name": "dal"})
    assert Food.objects.filter(key="dal").count() == 1


def test_search_offers_recipes_only_on_meal_pages(logged_in, chilli):
    url = reverse("meals:food_search")
    plain = logged_in.get(url, {"q": "chil"}).json()["results"]
    assert plain == []
    found = logged_in.get(url, {"q": "chil", "recipes": "1"}).json()["results"]
    assert found[0]["name"] == "Chilli" and found[0]["recipe"] and found[0]["unit"] == "×"
    assert found[0]["usual"] == 1.0  # never had: one serving


def test_new_meal_with_a_food_and_a_recipe(logged_in, chilli):
    rice = _food("Rice")
    url = reverse("meals:meal_new") + f"?day={DAY.isoformat()}&type=dinner"
    assert logged_in.get(url).status_code == 200
    r = logged_in.post(
        url,
        {
            "meal_type": "dinner",
            "date": DAY.isoformat(),
            "time": "19:30",
            "notes": "",
            "items-TOTAL_FORMS": "0",
            "items-INITIAL_FORMS": "0",
            "add_food-0": str(rice.pk),
            "add_amount-0": "150",
            "add_food-1": str(chilli.pk),
            "add_amount-1": "1",
            "add_food-2": "",
            "add_amount-2": "",
        },
    )
    meal = Meal.objects.get()
    assert r.url == reverse("meals:meal", args=[meal.pk])
    assert meal.meal_type == "dinner" and meal.date == DAY and meal.source_entry is None
    assert meal.items.get(food=rice, dish__isnull=True).grams == 150
    dish = Dish.objects.get(meal=meal)
    assert dish.recipe == chilli and dish.portion == 0.25
    assert {(i.food.name, i.grams) for i in dish.items.all()} == {("Mince", 125), ("Beans", 100)}


def test_new_meal_needs_a_food_and_amounts(logged_in):
    rice = _food("Rice")
    base = {
        "meal_type": "lunch",
        "date": DAY.isoformat(),
        "time": "",
        "items-TOTAL_FORMS": "0",
        "items-INITIAL_FORMS": "0",
    }
    page = logged_in.post(reverse("meals:meal_new"), base).content.decode()
    assert "Add at least one food" in page
    page = logged_in.post(
        reverse("meals:meal_new"), {**base, "add_food-0": str(rice.pk), "add_amount-0": ""}
    ).content.decode()
    assert "Rice: give an amount" in page
    assert f'name="add_food-0" value="{rice.pk}" data-new-food' in page  # still in the list
    assert not Meal.objects.exists()


def test_new_lunch_joins_the_days_lunch(logged_in, user):
    rice, egg = _food("Rice"), _food("Egg")
    lunch = Meal.objects.create(date=DAY, meal_type="lunch", user=user)
    MealItem.objects.create(meal=lunch, food=rice, grams=100)
    r = logged_in.post(
        reverse("meals:meal_new"),
        {
            "meal_type": "lunch",
            "date": DAY.isoformat(),
            "time": "",
            "items-TOTAL_FORMS": "0",
            "items-INITIAL_FORMS": "0",
            "add_food-0": str(egg.pk),
            "add_amount-0": "50",
        },
    )
    assert r.url == reverse("meals:meal", args=[lunch.pk])
    assert Meal.objects.count() == 1 and lunch.items.count() == 2


def test_meal_edit_adds_foods(logged_in):
    rice, egg = _food("Rice"), _food("Egg", basis=Food.Basis.PER_SERVING, serving_label="1 egg")
    meal = Meal.objects.create(date=DAY, meal_type="breakfast")
    item = MealItem.objects.create(meal=meal, food=rice, grams=100)
    logged_in.post(
        reverse("meals:meal_edit", args=[meal.pk]),
        {
            "meal_type": "breakfast",
            "date": DAY.isoformat(),
            "time": "",
            "notes": "",
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "1",
            "items-0-id": str(item.pk),
            "items-0-grams": "100",
            "items-0-servings": "",
            "items-0-cooked_grams": "",
            "add_food-0": str(egg.pk),
            "add_amount-0": "2",
        },
    )
    assert meal.items.get(food=egg).servings == 2


def test_new_food_dialog_on_meal_pages_returns_the_food(logged_in):
    r = logged_in.post(
        reverse("meals:food_quick_new"),
        {"name": "Jam", "nf_basis": "100g", "kcal": "250", "carbs_g": "60", "how": "save"},
    )
    data = r.json()
    assert data["name"] == "Jam" and data["unit"] == "g" and data["one"][0] == 2.5
    r = logged_in.post(reverse("meals:food_quick_new"), {"name": "jam", "how": "save"})
    assert r.status_code == 400 and "already saved" in r.json()["error"]


def test_day_page_has_the_add_meal_key(logged_in):
    page = logged_in.get(reverse("meals:day", args=[DAY.isoformat()])).content.decode()
    assert reverse("meals:meal_new") + f"?day={DAY.isoformat()}" in page
    assert reverse("meals:food_list") in page and reverse("meals:recipe_list") in page


def test_ingredient_only_foods_are_never_suggested(user):
    from trackers.meals.models import Nutrition
    from trackers.meals.views import suggest_food

    oil = _food("Olive oil", kcal=884, protein_g=0, carbs_g=0, fat_g=100)
    flour = _food("Flour", kcal=364, protein_g=10, carbs_g=76, fat_g=1, is_ingredient=True)
    meal = Meal.objects.create(date=DAY, meal_type="lunch")
    MealItem.objects.create(meal=meal, food=flour, grams=100)
    MealItem.objects.create(meal=meal, food=oil, grams=10)
    targets = {"kcal": 2200, "protein": 150, "carbs": 240, "fat": 75}
    assert suggest_food(Nutrition(), targets) is None  # flour fits but is ingredient only
    flour.is_ingredient = False
    flour.save()
    assert suggest_food(Nutrition(), targets)["food"] == flour


def test_food_edit_and_dialog_set_ingredient_only(logged_in):
    logged_in.post(
        reverse("meals:food_new"),
        {
            "name": "Stock",
            "basis": "100g",
            "kcal": "5",
            "protein_g": "0",
            "carbs_g": "0",
            "fat_g": "0",
            "is_ingredient": "on",
            "how": "save",
        },
    )
    assert Food.objects.get(name="Stock").is_ingredient
    logged_in.post(
        reverse("meals:food_quick_new"),
        {"name": "Ghee", "nf_basis": "100g", "kcal": "900", "is_ingredient": "on", "how": "save"},
    )
    assert Food.objects.get(name="Ghee").is_ingredient

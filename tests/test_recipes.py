"""Every dish is a version of a recipe: recipes made from repeated dishes, how a dish
differs from its recipe, matching a recipe to a dish, and the recipe pages."""

from datetime import date, timedelta

import pytest
from django.urls import reverse

from journal.models import Entry
from trackers.meals import services
from trackers.meals.models import Dish, Food
from trackers.meals.services import FoodValues, ItemData

pytestmark = pytest.mark.django_db

DAY = date(2026, 12, 3)


def _food(name, **values):
    values = {"kcal": 100, "protein_g": 10, "carbs_g": 10, "fat_g": 2, **values}
    food, _ = services.save_food(name, FoodValues(**values), estimate=False)
    return food


def _bowl(day, rice=200, chicken=150, extra=None):
    items = [
        ItemData("rice", grams=rice, dish="Rice bowl"),
        ItemData("chicken", grams=chicken, dish="Rice bowl"),
    ]
    if extra:
        items.append(ItemData(extra, grams=30, dish="Rice bowl"))
    meal, _ = services.log_meal(day=day, meal_type="dinner", items=items)
    return meal.dishes.get()


@pytest.fixture
def foods():
    return {n: _food(n) for n in ("Rice", "Chicken", "Sauce")}


def test_a_one_off_dish_stays_loose(foods):
    dish = _bowl(DAY)
    assert dish.recipe is None and not Food.objects.filter(is_recipe=True).exists()


def test_the_second_dish_of_a_name_becomes_a_recipe_and_both_join_it(foods):
    first = _bowl(DAY - timedelta(days=7), rice=100, chicken=75)
    second = _bowl(DAY)
    recipe = Food.objects.get(is_recipe=True)
    assert recipe.name == "Rice bowl" and recipe.recipe_servings == 1
    assert {(i.food.name, i.grams) for i in recipe.ingredients.all()} == {
        ("Rice", 200),
        ("Chicken", 150),
    }
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.recipe == recipe and first.portion == 1
    assert {d["kind"] for d in services.dish_differences(first)} == {"changed"}  # a smaller bowl
    assert second.recipe == recipe and second.portion == 1
    # A third joins the same recipe.
    third = _bowl(DAY + timedelta(days=1))
    assert third.recipe == recipe and Food.objects.filter(is_recipe=True).count() == 1


def test_a_plain_food_of_the_same_name_blocks_a_recipe(foods):
    _food("Rice bowl")
    _bowl(DAY - timedelta(days=1))
    assert _bowl(DAY).recipe is None


def test_dish_differences_and_matching_the_recipe(foods):
    _bowl(DAY - timedelta(days=1))
    _bowl(DAY - timedelta(days=2))
    recipe = Food.objects.get(is_recipe=True)
    same = _bowl(DAY - timedelta(days=3))
    assert services.dish_differences(same) == []
    dish = _bowl(DAY, rice=300, extra="sauce")
    dish.items.filter(food__name="Chicken").delete()
    kinds = {(d["kind"], d["food"].name) for d in services.dish_differences(dish)}
    assert kinds == {("changed", "Rice"), ("missing", "Chicken"), ("added", "Sauce")}
    services.match_recipe_to_dish(dish)
    assert {(i.food.name, i.grams) for i in recipe.ingredients.all()} == {
        ("Rice", 300),
        ("Sauce", 30),
    }
    assert services.dish_differences(dish) == []


def test_meal_view_dish_opens_its_recipe_and_updates_it(logged_in, foods):
    _bowl(DAY - timedelta(days=2))
    _bowl(DAY - timedelta(days=1))
    dish = _bowl(DAY, rice=300)
    recipe = dish.recipe
    page = logged_in.get(reverse("meals:meal", args=[dish.meal_id])).content.decode()
    assert reverse("meals:food", args=[recipe.pk]) in page
    assert "Differs from the recipe" in page
    url = reverse("meals:dish_to_recipe", args=[dish.pk])
    assert url in page
    assert logged_in.post(url).status_code == 302
    assert recipe.ingredients.get(food__name="Rice").grams == 300


def test_recipe_page_list_and_edit(logged_in, foods):
    _bowl(DAY - timedelta(days=1))
    _bowl(DAY)
    recipe = Food.objects.get(is_recipe=True)
    page = logged_in.get(reverse("meals:food", args=[recipe.pk])).content.decode()
    assert (
        reverse("meals:recipe_edit", args=[recipe.pk]) in page
        and reverse("meals:recipe_list") in page
    )
    assert "Dinner" in page  # times-had sheet
    listing = logged_in.get(reverse("meals:recipe_list")).content.decode()
    assert "Rice bowl" in listing and reverse("meals:food", args=[recipe.pk]) in listing

    url = reverse("meals:recipe_edit", args=[recipe.pk])
    assert "data-food-search" in logged_in.get(url).content.decode()
    rice, chicken = recipe.ingredients.order_by("food__name").reverse()
    data = {
        "servings": "2",
        "cooked_grams": "",
        f"amount-{rice.pk}": "250",
        f"amount-{chicken.pk}": "150",
        f"remove-{chicken.pk}": "on",
        "add_food-0": str(foods["Sauce"].pk),
        "add_amount-0": "40",
        "add_food-1": "",
        "add_amount-1": "",
    }
    assert logged_in.post(url, data).status_code == 302
    recipe.refresh_from_db()
    assert recipe.recipe_servings == 2
    assert {(i.food.name, i.grams) for i in recipe.ingredients.all()} == {
        ("Rice", 250),
        ("Sauce", 40),
    }
    # Past meals keep their own copy.
    assert Dish.objects.first().items.filter(food__name="Chicken").exists()
    bad = logged_in.post(url, {f"amount-{rice.pk}": "x"}).content.decode()
    assert "not a number" in bad


def test_recipe_edit_adds_several_ingredients_at_once(logged_in, foods):
    _bowl(DAY - timedelta(days=1))
    _bowl(DAY)
    recipe = Food.objects.get(is_recipe=True)
    url = reverse("meals:recipe_edit", args=[recipe.pk])
    page = logged_in.get(url).content.decode()
    # One entry row (food, amount, plus key) and a blank new row for the page to fill in.
    assert "data-re-entry" in page and "data-re-plus" in page and 'id="re-new-tpl"' in page
    rice, chicken = recipe.ingredients.order_by("food__name").reverse()
    kimchi = Food.objects.create(name="Kimchi", kcal=20)
    oil = Food.objects.create(name="Chilli oil", kcal=800)
    base = {f"amount-{rice.pk}": "250", f"amount-{chicken.pk}": "150", "servings": "2"}
    form = {
        **base,
        "add_food-0": str(foods["Sauce"].pk),
        "add_amount-0": "40",
        "add_food-1": str(kimchi.pk),
        "add_amount-1": "50",
        "add_food-2": str(oil.pk),
        "add_amount-2": "",
        "add_food-3": "",
        "add_amount-3": "",
    }
    # One missing amount stops the save and keeps every picked row on the page.
    bad = logged_in.post(url, form).content.decode()
    assert "Chilli oil: give an amount." in bad
    assert f'name="add_food-2" value="{oil.pk}" data-new-food' in bad
    assert recipe.ingredients.count() == 2
    form["add_amount-2"] = "5"
    assert logged_in.post(url, form).status_code == 302
    assert {(i.food.name, i.grams) for i in recipe.ingredients.all()} == {
        ("Rice", 250),
        ("Chicken", 150),
        ("Sauce", 40),
        ("Kimchi", 50),
        ("Chilli oil", 5),
    }
    # A recipe can't be added to itself.
    logged_in.post(url, {**base, "add_food-0": str(recipe.pk), "add_amount-0": "1"})
    assert not recipe.ingredients.filter(food=recipe).exists()


def test_new_food_dialog_on_recipe_edit(logged_in, foods):
    _bowl(DAY - timedelta(days=1))
    _bowl(DAY)
    recipe = Food.objects.get(is_recipe=True)
    page = logged_in.get(reverse("meals:recipe_edit", args=[recipe.pk])).content.decode()
    # The dialog makes the food with fetch and drops it into an add row, so typed
    # changes on the page are kept; "ingredient only" starts ticked here.
    assert reverse("meals:food_quick_new") in page and "data-quick-food" in page
    assert 'name="is_ingredient" checked' in page
    url = reverse("meals:food_quick_new")
    res = logged_in.post(
        url,
        {"name": "Kimchi", "nf_basis": "100g", "kcal": "20", "how": "save", "is_ingredient": "on"},
    )
    kimchi = Food.objects.get(name="Kimchi")
    assert res.json()["pk"] == kimchi.pk and kimchi.is_ingredient and not kimchi.is_estimate
    logged_in.post(url, {"name": "Chilli oil", "nf_basis": "100g", "how": "estimate"})
    oil = Food.objects.get(name="Chilli oil")
    assert oil.is_estimate and oil.kcal == 0
    assert "Chilli oil" in Entry.objects.latest("created_at").text  # queued for brigit


def test_find_meals_lists_a_saved_recipe_for_the_question(foods):
    from datetime import datetime

    from django.utils import timezone

    from agent.contract import ToolContext
    from trackers.meals.tracker import FindMealsArgs, MealsTracker, _find_meals

    _bowl(DAY - timedelta(days=2))
    _bowl(DAY - timedelta(days=1), rice=300)
    ctx = ToolContext(now=timezone.make_aware(datetime(2026, 12, 4, 9, 0)))
    result = _find_meals(ctx, FindMealsArgs(food="rice bowl", days=90))
    assert result.data["saved_recipes"] == [
        "Rice bowl (makes 1 serving): 300 g rice, 150 g chicken"
    ]
    assert len(result.data["earlier_dishes"]) == 2
    # The prompt tells brigit to still ask, offering the recipe as written.
    assert "your usual" in MealsTracker.change_guidance


def test_an_unused_food_deletes_from_its_change_card(logged_in, foods):
    page = logged_in.get(reverse("meals:food", args=[foods["Sauce"].pk])).content.decode()
    assert "Change this food" in page and "data-confirm" in page
    assert logged_in.get(reverse("meals:food_delete", args=[foods["Sauce"].pk])).status_code == 302
    assert Food.objects.filter(pk=foods["Sauce"].pk).exists()  # a GET only goes back
    r = logged_in.post(reverse("meals:food_delete", args=[foods["Sauce"].pk]))
    assert r.url == reverse("meals:food_list") and not Food.objects.filter(name="Sauce").exists()


def test_a_food_in_use_has_no_delete_and_cannot_be_deleted(logged_in, foods):
    _bowl(DAY)
    rice = foods["Rice"]
    page = logged_in.get(reverse("meals:food", args=[rice.pk])).content.decode()
    assert "data-confirm" not in page and "Used in 1 meal, so it can" in page
    logged_in.post(reverse("meals:food_delete", args=[rice.pk]))
    assert Food.objects.filter(pk=rice.pk).exists()


def test_a_recipe_deletes_even_with_dishes_which_keep_their_foods(logged_in, foods):
    _bowl(DAY - timedelta(days=7))
    _bowl(DAY)
    recipe = Food.objects.get(is_recipe=True)
    page = logged_in.get(reverse("meals:food", args=[recipe.pk])).content.decode()
    assert "Change this recipe" in page and "data-confirm" in page
    r = logged_in.post(reverse("meals:food_delete", args=[recipe.pk]))
    assert r.url == reverse("meals:recipe_list") and not Food.objects.filter(pk=recipe.pk).exists()
    dishes = Dish.objects.all()
    assert dishes.count() == 2 and all(d.recipe is None and d.items.count() == 2 for d in dishes)


def test_food_search_narrows_by_every_word_and_skips_recipes(logged_in, foods):
    _bowl(DAY - timedelta(days=1))
    _bowl(DAY)
    recipe = Food.objects.get(is_recipe=True)
    _food("Chicken thigh")
    url = reverse("meals:food_search")

    def names(q, **kw):
        return [r["name"] for r in logged_in.get(url, {"q": q, **kw}).json()["results"]]

    assert recipe.name not in names("")
    assert names("chick") == ["Chicken", "Chicken thigh"]  # used first, then by name
    assert names("thigh chi") == ["Chicken thigh"]
    assert names("zzz") == []
    assert names("chick", exclude=foods["Chicken"].pk) == ["Chicken thigh"]


def _ctx():
    from datetime import datetime

    from django.utils import timezone

    from agent.contract import ToolContext

    return ToolContext(now=timezone.make_aware(datetime(2026, 12, 4, 9, 0)))


def test_find_recipes_shows_the_recipe_and_versions_that_differ(foods):
    from trackers.meals.tracker import FindRecipesArgs, _find_recipes

    _bowl(DAY - timedelta(days=3), rice=300)  # bigger bowl
    _bowl(DAY - timedelta(days=2))  # makes the recipe from this one
    _bowl(DAY - timedelta(days=1))  # same as the recipe: not a variant
    _bowl(DAY, extra="sauce")
    result = _find_recipes(_ctx(), FindRecipesArgs(name="rice bowl"))
    [found] = result.data["recipes"]
    assert found["recipe"] == "Rice bowl (makes 1 serving): 200 g rice, 150 g chicken"
    versions = found["earlier_versions"]
    assert len(versions) == 2
    assert "Thu 03 Dec" in versions[0] and "sauce" in versions[0].lower()
    assert "300 g" in versions[1]


def test_find_recipes_finds_the_recipe_among_many_similar_foods(foods):
    from trackers.meals.tracker import FindRecipesArgs, _find_recipes

    for n in range(20):
        _food(f"Rice bowl topping {n}")
    _bowl(DAY - timedelta(days=1))
    _bowl(DAY)
    result = _find_recipes(_ctx(), FindRecipesArgs(name="Rice  Bowl"))
    assert [r["recipe"].split(" (")[0] for r in result.data["recipes"]] == ["Rice bowl"]


def test_no_recipe_points_brigit_at_find_meals(foods):
    from trackers.meals.tracker import FindRecipesArgs, _find_recipes

    result = _find_recipes(_ctx(), FindRecipesArgs(name="stir fry"))
    assert result.ok and "find_meals" in result.message and not result.data


def test_recipes_come_first_in_the_context_tools_and_prompt(foods):
    from trackers.meals.tracker import MealsTracker

    _bowl(DAY - timedelta(days=1))
    _bowl(DAY)
    tracker = MealsTracker()
    context = tracker.context(_ctx())
    assert "Saved recipes (find_recipes shows them): Rice bowl" in context
    assert "Rice bowl" not in context.split("Most used foods")[1]
    names = [t.name for t in tracker.tools()]
    assert names.index("find_recipes") < names.index("find_meals")
    guidance = MealsTracker.change_guidance
    dishes = guidance[guidance.index("Dishes and recipes:") :]
    assert dishes.index("find_recipes") < dishes.index("find_meals")


def test_rating_a_recipe_from_its_page_and_from_a_meal(logged_in, foods):
    from trackers.meals.models import RecipeRating

    _bowl(DAY - timedelta(days=1))
    second = _bowl(DAY)
    recipe = Food.objects.get(is_recipe=True)
    url = reverse("meals:recipe_rate", args=[recipe.pk])
    assert logged_in.post(url, {"stars": "3", "notes": "Bit dry"}).status_code == 302
    logged_in.post(url, {"stars": "5", "dish": second.pk, "next": "/meals/"})
    bad = logged_in.post(url, {"stars": "9"}, follow=True).content.decode()
    assert "Pick 1 to 5 stars." in bad
    latest, first = RecipeRating.objects.all()
    assert (latest.stars, latest.dish, first.stars, first.notes) == (5, second, 3, "Bit dry")
    page = logged_in.get(reverse("meals:food", args=[recipe.pk])).content.decode()
    assert "Your rating" in page and "5/5 since" in page and "Bit dry" in page
    listing = logged_in.get(reverse("meals:recipe_list"), {"s": "rating"}).content.decode()
    assert 'title="5 out of 5"' in listing
    meal = logged_in.get(reverse("meals:meal", args=[second.meal.pk])).content.decode()
    assert "You rated it" in meal

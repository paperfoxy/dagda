from datetime import date, datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from agent.llm import AssistantMessage, ScriptedLLM, call
from dagda import days
from tests.test_runner import drain, plan, task
from trackers.meals import services
from trackers.meals.models import Food, Meal, MealItem, Nutrition
from trackers.meals.services import FoodValues, ItemData
from trackers.meals.tracker import MealsTracker

pytestmark = pytest.mark.django_db

DAY = date(2026, 12, 3)


def _now():
    return timezone.make_aware(datetime(2026, 12, 3, 9, 0))


def _food(name, basis="100g", **values):
    food, _ = services.save_food(name, FoodValues(basis=basis, **values), estimate=False)
    return food


def _oats():
    return _food("Oats", kcal=380, protein_g=13, carbs_g=60, fat_g=7, fibre_g=10, serving_grams=40)


def _egg():
    return _food(
        "Egg",
        basis="serving",
        kcal=72,
        protein_g=6.3,
        carbs_g=0.4,
        fat_g=4.8,
        serving_label="1 egg",
        serving_grams=50,
    )


# --- macro maths ---------------------------------------------------------------


def test_per_100g_food_scales_by_grams():
    n = _oats().nutrition_for(grams=50)
    assert (n.kcal, n.protein_g, n.carbs_g, n.fat_g, n.fibre_g) == (190, 6.5, 30, 3.5, 5)


def test_per_100g_food_by_servings_uses_serving_weight():
    assert _oats().nutrition_for(servings=2).kcal == pytest.approx(304)  # 2 × 40 g


def test_per_serving_food_scales_by_servings_and_grams():
    egg = _egg()
    assert egg.nutrition_for(servings=2).protein_g == pytest.approx(12.6)
    assert egg.nutrition_for(grams=100).kcal == pytest.approx(144)  # 100 g = 2 eggs


def test_amount_that_cannot_be_measured_is_refused():
    rice = _food("Rice", kcal=130)
    with pytest.raises(ValueError, match="give grams"):
        rice.nutrition_for(servings=1)
    with pytest.raises(ValueError, match="not both"):
        rice.nutrition_for(grams=1, servings=1)


def test_nutrition_adds_and_tracks_estimates():
    total = Nutrition(kcal=100, protein_g=5) + Nutrition(kcal=50, fat_g=2, estimated=True)
    assert (total.kcal, total.protein_g, total.fat_g, total.estimated) == (150, 5, 2, True)
    assert total.label() == "~150 kcal, P 5 g, C 0 g, F 2 g"


def test_impossible_values_are_refused():
    with pytest.raises(ValueError, match="impossible"):
        _food("Butter", kcal=7170)
    with pytest.raises(ValueError, match="negative"):
        _food("Bad", kcal=-1)


def test_recipe_values_come_from_ingredients():
    _oats()
    milk = _food("Semi-skimmed milk", kcal=47, protein_g=3.5, carbs_g=4.8, fat_g=1.7)
    recipe, created = services.save_recipe(
        "Porridge",
        [ItemData("Oats", grams=80), ItemData(milk.name, grams=300)],
        servings=2,
    )
    assert created and recipe.is_recipe and recipe.basis == Food.Basis.PER_100G
    whole = 380 * 0.8 + 47 * 3  # 445 kcal in 380 g
    assert recipe.kcal == pytest.approx(whole / 380 * 100, abs=0.01)
    assert recipe.serving_grams == 190
    assert recipe.nutrition_for(servings=1).kcal == pytest.approx(whole / 2, abs=0.1)


def test_recipe_with_cooked_weight_and_refresh_after_correction():
    _oats()
    recipe, _ = services.save_recipe("Oat bake", [ItemData("Oats", grams=100)], cooked_grams=200)
    assert recipe.kcal == pytest.approx(190)
    oats, _ = services.save_food("Oats", FoodValues(kcal=400), estimate=False)
    services.refresh_recipes_using(oats)
    recipe.refresh_from_db()
    assert recipe.kcal == pytest.approx(200)


def test_recipe_without_weights_is_per_serving():
    _food("Wrap", basis="serving", kcal=72, serving_label="1 wrap")  # no serving weight
    recipe, _ = services.save_recipe("Wrap stack", [ItemData("Wrap", servings=3)], servings=1)
    assert recipe.basis == Food.Basis.PER_SERVING
    assert recipe.kcal == pytest.approx(216)


# --- logging -------------------------------------------------------------------


def test_log_meal_joins_same_meal_and_estimates_unknown_foods():
    _oats()
    meal, created = services.log_meal(
        day=DAY, meal_type="breakfast", items=[ItemData("oats", grams=50)]
    )
    assert created
    banana_values = FoodValues(
        basis="serving", kcal=105, protein_g=1.3, carbs_g=27, fat_g=0.4, serving_label="1 banana"
    )
    same, created = services.log_meal(
        day=DAY, meal_type="breakfast", items=[ItemData("Banana", servings=1, values=banana_values)]
    )
    assert not created and same.pk == meal.pk
    assert Food.objects.get(name="Banana").is_estimate
    n = meal.nutrition()
    assert n.kcal == pytest.approx(295) and n.estimated
    lunch, created = services.log_meal(
        day=DAY, meal_type="lunch", items=[ItemData("Oats", grams=10)]
    )
    assert created and lunch.pk != meal.pk
    assert services.day_totals(DAY).total.kcal == pytest.approx(333)


def test_unknown_food_without_values_is_refused():
    with pytest.raises(ValueError, match="not a known food"):
        services.log_meal(day=DAY, meal_type="snack", items=[ItemData("Mystery", grams=10)])
    assert not Meal.objects.exists()


def test_first_item_problem_stops_the_meal():
    _oats()
    with pytest.raises(ValueError, match="^Tea is not a known food"):
        services.log_meal(
            day=DAY,
            meal_type="breakfast",
            items=[
                ItemData("Oats", grams=50),
                ItemData("Tea"),
                ItemData("Protein powder", grams=30),
            ],
        )
    assert not Meal.objects.exists() and Food.objects.count() == 1


def test_amount_slips_are_forgiven():
    _oats()
    _egg()
    meal, _ = services.log_meal(
        day=DAY,
        meal_type="breakfast",
        items=[ItemData("Egg"), ItemData("Oats", grams=50, servings=1)],
    )
    egg = meal.items.get(food__name="Egg")
    oats = meal.items.get(food__name="Oats")
    assert (egg.grams, egg.servings) == (None, 1)
    assert (oats.grams, oats.servings) == (50, None)
    scoop = FoodValues(
        basis="serving", kcal=120, protein_g=24, carbs_g=3, fat_g=1.5, serving_label="1 scoop"
    )
    meal, _ = services.log_meal(
        day=DAY,
        meal_type="snack",
        items=[ItemData("Protein powder", grams=30, servings=1, values=scoop)],
    )
    item = meal.items.get()
    assert (item.grams, item.servings) == (None, 1)


def test_change_and_remove_items():
    _oats()
    _egg()
    meal, _ = services.log_meal(
        day=DAY,
        meal_type="breakfast",
        items=[ItemData("Oats", grams=50), ItemData("Egg", servings=2)],
    )
    services.set_item_amount(meal, "oats", grams=80)
    assert meal.items.get(food__name="Oats").grams == 80
    with pytest.raises(ValueError, match="It has"):
        services.remove_item(meal, "Toast")
    assert not services.remove_item(meal, "Egg")
    assert services.remove_item(meal, "Oats")
    assert not Meal.objects.exists()


# --- tools ---------------------------------------------------------------------


def _run(tool_name, /, **arguments):
    tool = next(t for t in MealsTracker().tools() if t.name == tool_name)
    return tool.handler(ToolContext(now=_now()), tool.args.model_validate(arguments))


def test_log_meal_tool_with_new_food():
    _oats()
    result = _run(
        "log_meal",
        meal="breakfast",
        items=[
            {"food": "Oats", "grams": 50},
            {
                "food": "Blueberries",
                "grams": 80,
                "new_food": {
                    "basis": "100g",
                    "kcal": 57,
                    "protein_g": 0.7,
                    "carbs_g": 14,
                    "fat_g": 0.3,
                },
            },
        ],
    )
    assert result.ok and "Logged [id" in result.message and "Blueberries" in result.message
    assert Meal.objects.get().date == DAY


def test_log_meal_tool_accepts_nutrition_on_the_item():
    result = _run(
        "log_meal",
        meal="breakfast",
        items=[
            {
                "food": "Tea",
                "servings": 1,
                "basis": "serving",
                "kcal": 2,
                "protein_g": 0,
                "carbs_g": 0.3,
                "fat_g": 0,
                "serving_label": "1 cup",
            }
        ],
    )
    assert result.ok
    assert Food.objects.get(name="Tea").serving_label == "1 cup"


def test_complex_breakfast_end_to_end(enqueue):
    """Several new foods in one meal: each round fixes one problem, and there are
    enough rounds to get through them all."""
    entry = enqueue(
        "had banana porridge with 50g oats and a cup of tea with a scoop of protein powder"
        " and 200ml milk"
    )

    def food(name, basis, kcal, **amount):
        return {
            "food": name,
            **amount,
            "new_food": {
                "basis": basis,
                "kcal": kcal,
                "protein_g": 1,
                "carbs_g": 1,
                "fat_g": 1,
            },
        }

    good = [
        food("Porridge oats", "100g", 380, grams=40),
        food("Banana", "serving", 105, servings=1),
        food("Tea", "serving", 2, servings=1),
        food("Protein powder", "serving", 120, servings=1),
        food("Semi-skimmed milk", "100g", 50, grams=200),
    ]
    tries = []
    for fixed in range(2, 6):  # foods from this index on still lack nutrition
        items = [dict(item) for item in good]
        for item in items[fixed:]:
            item.pop("new_food")
        tries.append(AssistantMessage(tool_calls=[call("log_meal", meal="breakfast", items=items)]))
    client = ScriptedLLM(
        [
            plan(
                task(
                    1,
                    "Record breakfast: banana porridge, tea, protein powder, milk",
                    tracker="meals",
                )
            ),
            *tries,
            "Logged breakfast.",
        ]
    )
    drain(client)
    assert entry.status == "done"
    errors = list(
        entry.jobs.get(kind="task").tool_calls.filter(ok=False).values_list("message", flat=True)
    )
    assert [e.split(" is not")[0] for e in errors] == ["Tea", "Protein powder", "Semi-skimmed milk"]
    assert Meal.objects.get().items.count() == 5


def test_save_food_from_person_clears_estimate_and_find_tools():
    _run(
        "save_food",
        name="Oats",
        nutrition={"basis": "100g", "kcal": 370, "protein_g": 12, "carbs_g": 58, "fat_g": 7},
    )
    assert Food.objects.get().is_estimate
    _run(
        "save_food",
        name="oats",
        from_person=True,
        nutrition={"basis": "100g", "kcal": 375, "protein_g": 12, "carbs_g": 59, "fat_g": 7},
    )
    food = Food.objects.get()
    assert not food.is_estimate and food.kcal == 375
    assert "375 kcal" in _run("find_foods", name="oat").data["foods"][0]
    _run("log_meal", meal="lunch", items=[{"food": "Oats", "grams": 100}])
    found = _run("find_meals", date="today")
    assert "[id" in found.data["meals"][0] and "375 kcal" in found.data["day_totals"][0]


def test_meal_edit_tools():
    _oats()
    meal_id = _run("log_meal", meal="breakfast", items=[{"food": "Oats", "grams": 50}]).data[
        "meal_id"
    ]
    _run("update_meal", meal_id=meal_id, meal="snack", time="10:30")
    _run("change_item", meal_id=meal_id, food="Oats", grams=60)
    meal = Meal.objects.get()
    assert (meal.meal_type, meal.time.hour, meal.items.get().grams) == ("snack", 10, 60)
    assert "Deleted" in _run("delete_meal", meal_id=meal_id).message
    assert not Meal.objects.exists()


def test_context_shows_today_and_known_foods():
    _oats()
    services.log_meal(day=DAY, meal_type="breakfast", items=[ItemData("Oats", grams=100)])
    text = MealsTracker().context(ToolContext(now=_now()))
    assert "Today so far: 380 kcal" in text and "Oats (per 100 g)" in text


def test_meal_entry_end_to_end(enqueue):
    _oats()
    entry = enqueue("porridge with 50g oats for breakfast")
    client = ScriptedLLM(
        [
            plan(task(1, "Record 50 g oats for breakfast today", tracker="meals")),
            AssistantMessage(
                tool_calls=[
                    call("log_meal", meal="breakfast", items=[{"food": "Oats", "grams": 50}])
                ]
            ),
            "Logged breakfast: 190 kcal.",
        ]
    )
    drain(client)
    assert entry.status == "done"
    assert Meal.objects.get().source_entry == entry
    system = client.calls[1]["messages"][0]["content"]
    assert "Notes on Meals:" in system and "at the gym" not in system


# --- pages ---------------------------------------------------------------------


def test_day_page_and_navigation(logged_in):
    _oats()
    today = days.today()
    services.log_meal(day=today, meal_type="breakfast", items=[ItemData("Oats", grams=50)])
    html = logged_in.get(reverse("meals:today")).content.decode()
    assert "Today" in html and "Oats" in html and "190" in html
    assert logged_in.get(reverse("meals:day", args=["not-a-date"])).status_code == 404
    assert logged_in.get(reverse("meals:day", args=["2026-01-01"])).status_code == 200


def test_meal_edit_and_delete_pages(logged_in):
    _oats()
    meal, _ = services.log_meal(day=DAY, meal_type="breakfast", items=[ItemData("Oats", grams=50)])
    item = meal.items.get()
    url = reverse("meals:meal_edit", args=[meal.pk])
    assert logged_in.get(url).status_code == 200
    data = {
        "meal_type": "breakfast",
        "date": "2026-12-03",
        "time": "",
        "notes": "",
        "items-TOTAL_FORMS": "1",
        "items-INITIAL_FORMS": "1",
        "items-MIN_NUM_FORMS": "0",
        "items-MAX_NUM_FORMS": "1000",
        "items-0-id": str(item.pk),
        "items-0-grams": "70",
        "items-0-servings": "",
    }
    response = logged_in.post(url, data)
    assert response.status_code == 302 and response.url == reverse("meals:meal", args=[meal.pk])
    assert MealItem.objects.get().grams == 70
    bad = dict(data, **{"items-0-servings": "1"})
    assert "not both" in logged_in.post(url, bad).content.decode()
    delete = reverse("meals:meal_delete", args=[meal.pk])
    assert logged_in.get(delete).url == reverse(
        "meals:meal", args=[meal.pk]
    )  # no page; the key confirms
    logged_in.post(delete)
    assert not Meal.objects.exists()


def test_food_pages_correct_estimates(logged_in):
    food, _ = services.save_food("Granola", FoodValues(kcal=450), estimate=True)
    assert "~" in logged_in.get(reverse("meals:food_list")).content.decode()
    url = reverse("meals:food_edit", args=[food.pk])
    data = {
        "name": "Granola",
        "basis": "100g",
        "serving_label": "",
        "serving_grams": "",
        "kcal": "460",
        "protein_g": "9",
        "carbs_g": "60",
        "fat_g": "18",
        "fibre_g": "6",
    }
    assert logged_in.post(url, data).status_code == 302
    food.refresh_from_db()
    assert food.kcal == 460 and not food.is_estimate


def test_meal_pages_need_login(client):
    assert "/login/" in client.get(reverse("meals:today")).url


# --- meal times, types and snacks ---------------------------------------------


def _at(hour, minute=0, day=DAY):
    return timezone.make_aware(datetime(day.year, day.month, day.day, hour, minute))


def _log_at(entered, **arguments):
    from journal.models import Entry

    entry = Entry.objects.create(text="had 100 g of it")
    Entry.objects.filter(pk=entry.pk).update(created_at=entered)
    entry.refresh_from_db()
    tool = next(t for t in MealsTracker().tools() if t.name == "log_meal")
    # The job runs an hour after the entry was typed; the entry's time counts.
    ctx = ToolContext(now=entered + timezone.timedelta(hours=1), entry=entry)
    result = tool.handler(ctx, tool.args.model_validate(arguments))
    assert result.ok, result.message
    return Meal.objects.get(pk=result.data["meal_id"])


def test_meal_type_is_worked_out_from_the_time():
    from datetime import time

    assert services.infer_meal_type(time(7, 30)) == "breakfast"
    assert services.infer_meal_type(time(11)) == "lunch"
    assert services.infer_meal_type(time(15, 30)) == "snack"
    assert services.infer_meal_type(time(19)) == "dinner"
    assert services.infer_meal_type(time(23)) == "snack"
    assert services.infer_meal_type(None) == "snack"


def test_food_is_eaten_when_the_entry_was_typed():
    _oats()
    meal = _log_at(_at(8, 15), items=[{"food": "Oats", "grams": 40}])
    assert (meal.meal_type, meal.time.strftime("%H:%M"), meal.date) == ("breakfast", "08:15", DAY)
    lunch = _log_at(_at(12, 40), items=[{"food": "Oats", "grams": 40}])
    assert (lunch.meal_type, lunch.time.strftime("%H:%M")) == ("lunch", "12:40")


def test_stated_meal_or_time_wins():
    _oats()
    dinner = _log_at(_at(9), meal="dinner", items=[{"food": "Oats", "grams": 40}])
    assert dinner.meal_type == "dinner" and dinner.time is None
    late = _log_at(_at(9), meal="breakfast", time="07:10", items=[{"food": "Oats", "grams": 40}])
    assert late.time.strftime("%H:%M") == "07:10"
    yesterday = _log_at(_at(9), date="yesterday", items=[{"food": "Oats", "grams": 40}])
    assert yesterday.time is None and yesterday.meal_type == "snack"


def test_snacks_are_kept_apart_and_shown_in_time_order():
    _oats()
    _egg()
    breakfast = _log_at(_at(8), items=[{"food": "Oats", "grams": 40}])
    morning = _log_at(_at(10), items=[{"food": "Egg"}])
    afternoon = _log_at(_at(15, 30), items=[{"food": "Egg"}])
    same = _log_at(_at(15, 50), items=[{"food": "Oats", "grams": 20}])
    lunch = _log_at(_at(12, 30), items=[{"food": "Oats", "grams": 60}])
    more_breakfast = _log_at(_at(9), items=[{"food": "Egg"}])
    evening = _log_at(_at(23), items=[{"food": "Egg"}])
    assert morning.meal_type == afternoon.meal_type == "snack" and morning != afternoon
    assert same == afternoon and afternoon.items.count() == 2
    assert more_breakfast == breakfast
    order = [m.pk for m in services.day_totals(DAY).meals]
    assert order == [breakfast.pk, morning.pk, lunch.pk, afternoon.pk, evening.pk]


def test_day_page_shows_each_snack(logged_in):
    _egg()
    _log_at(_at(15, 30), items=[{"food": "Egg"}])
    _log_at(_at(23), items=[{"food": "Egg"}])
    page = logged_in.get(reverse("meals:day", args=[DAY.isoformat()])).content.decode()
    assert page.count('title="Open snack">Snack</a></h2>') == 2


def test_early_dinner_keeps_the_entry_time():
    _oats()
    dinner = _log_at(_at(15, 45), meal="dinner", items=[{"food": "Oats", "grams": 40}])
    assert dinner.meal_type == "dinner" and dinner.time.strftime("%H:%M") == "15:45"
    late = _log_at(_at(12, 30), meal="breakfast", items=[{"food": "Oats", "grams": 40}])
    assert late.meal_type == "breakfast" and late.time.strftime("%H:%M") == "12:30"


def test_guidance_asks_for_meal_from_food_and_time():
    guidance = MealsTracker().guidance_for("change")
    assert "early dinner" in guidance and "the food and the time suggest" in guidance


def test_raw_weight_keeps_raw_nutrition_and_stores_cooked_weight():
    services.save_food(
        "Penne",
        FoodValues(kcal=350, protein_g=12, carbs_g=70, fat_g=1.5, raw=True),
        estimate=False,
    )
    meal, _ = services.log_meal(
        day=DAY,
        meal_type="dinner",
        items=[ItemData("penne", grams=100, cooked_grams=250)],
    )
    item = meal.items.get()
    assert item.cooked_grams == 250
    assert item.nutrition().kcal == pytest.approx(350)  # from the 100 g dry, not 250 g
    assert str(item) == "250 g cooked (100 g raw) Penne"
    services.set_item_amount(meal, "penne", cooked_grams=240)
    item.refresh_from_db()
    assert item.grams == 100 and item.cooked_grams == 240


def test_dish_logged_as_ingredients_is_found_by_its_name():
    _oats()
    meal, _ = services.log_meal(
        day=DAY,
        meal_type="dinner",
        items=[ItemData("oats", grams=50)],
        notes="Rice bowl",
    )
    found = services.find_meals(DAY, days=1, food="rice bowl")
    assert [m.pk for m in found] == [meal.pk]
    assert "(Rice bowl)" in services.describe_meal(meal)


def test_raw_item_name_drops_uncooked_and_new_raw_foods_are_refused():
    services.save_food(
        "Uncooked rice",
        FoodValues(kcal=360, protein_g=7, carbs_g=79, fat_g=1, raw=True),
        estimate=False,
    )
    meal, _ = services.log_meal(
        day=DAY,
        meal_type="dinner",
        items=[ItemData("uncooked rice", grams=75, cooked_grams=225)],
    )
    item = meal.items.get()
    assert str(item) == "225 g cooked (75 g raw) Rice"
    assert item.food.name == "Uncooked rice"  # the saved food keeps its raw name
    with pytest.raises(ValueError, match="log the cooked food instead"):
        services.log_meal(
            day=DAY,
            meal_type="dinner",
            items=[
                ItemData(
                    "dry lentils",
                    grams=50,
                    cooked_grams=125,
                    values=FoodValues(kcal=350, protein_g=25, carbs_g=60, fat_g=1),
                )
            ],
        )

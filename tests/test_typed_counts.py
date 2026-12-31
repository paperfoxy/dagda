"""Counts they typed that brigit left out, from the final replay (entries 104, 120, 134)."""

import pytest

from tests.test_conversation import _on, say  # noqa: F401  (the fixture switches it on)
from tests.test_whole import use
from trackers.meals.models import MealItem

pytestmark = pytest.mark.django_db


def one(label, kcal=180, basis="serving"):
    values = {"basis": basis, "kcal": kcal, "protein_g": 6, "carbs_g": 24, "fat_g": 7}
    return values | {"serving_label": label}


def log(*items):
    return use("log_meal", items=[{"food": f, "new_food": n, **more} for f, n, more in items])


def saved():
    return {i.food.name: (i.servings, i.grams) for i in MealItem.objects.select_related("food")}


def told(client, call=1):
    return [m for m in client.calls[call]["messages"] if m["role"] == "tool"][-1]["content"]


def test_a_count_left_out_goes_in(enqueue):
    call = log(
        ("vegan cheesy dough balls", one("1 ball"), {}), ("vegan haggis roll", one("1 roll"), {})
    )
    text = "dinner 2000. 3 vegan cheesy dough balls, 1 vegan haggis roll"
    entry, client = say(enqueue, text, call, "Logged.", "OK")
    assert entry.status == "done"
    assert saved()["vegan cheesy dough balls"] == (3, None)
    assert saved()["vegan haggis roll"][1] is None and saved()["vegan haggis roll"][0] in (None, 1)
    assert "Counted as they typed it: 3 of vegan cheesy dough balls" in told(client)


def test_one_foods_count_is_not_another_foods(enqueue):
    text = "3 korean fried chicken drumsticks, portion of boneless Korean fried chicken thigh"
    drum = ("korean fried chicken drumstick", one("1 drumstick"), {})
    thigh = ("boneless Korean fried chicken thigh", one("1 portion"), {})
    say(enqueue, text, log(drum, thigh), "Logged.", "OK")
    assert saved()[drum[0]][0] == 3 and saved()[thigh[0]][0] in (None, 1)
    MealItem.objects.all().delete()
    say(enqueue, text, log(thigh), log(drum), "Logged.", "OK")  # one at a time too
    assert saved()[drum[0]][0] == 3 and saved()[thigh[0]][0] in (None, 1)


@pytest.mark.parametrize(
    "text, food, new, says",
    [
        # per 100 g, "servings" can't work, so it isn't suggested on its own
        ("4 slices of schnitzel pizza", "schnitzel pizza", one("", 265, "100g"), '"basis"'),
        # three balls may be one and a half of these, or one of these
        ("3 stuffing balls", "stuffing balls", one("2 balls"), '"servings": 3'),
        ("2 sausages cooked", "sausage (pork)", one("1 sausage"), '"servings": 2'),
        ("3 chicken wings", "chicken wings", one("1 portion"), '"servings": 3'),
        ("300 g rice", "rice", one("", 130, "100g"), '"grams": 300'),
    ],
)
def test_a_count_that_may_not_fit_is_left_to_brigit(enqueue, text, food, new, says):
    _, client = say(enqueue, text, log((food, new, {})), "Sorry.", "OK")
    assert says in told(client).replace("\\", "") and not MealItem.objects.exists()


def test_a_slice_is_counted_by_its_label(enqueue):
    say(enqueue, "4 slices of pizza", log(("ham pizza", one("1 slice"), {})), "Logged.", "OK")
    assert saved() == {"ham pizza": (4, None)}


def test_a_meal_is_not_a_dish(enqueue):
    call = log(
        ("Yule log", one("1 slice"), {"servings": 1, "dish": "dessert"}),
        ("gyro", one("1 gyro"), {"servings": 1, "dish": "Lunch"}),
        ("rice", one("1 bowl"), {"servings": 1, "dish": "Rice bowl"}),
    )
    say(enqueue, "a slice of yule log, a gyro and a rice bowl", call, "Logged.", "OK")
    dishes = {i.food.name: i.dish and i.dish.name for i in MealItem.objects.all()}
    assert dishes == {"Yule log": None, "gyro": None, "rice": "Rice bowl"}

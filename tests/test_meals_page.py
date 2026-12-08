import re
from datetime import date, timedelta

import pytest
from django.urls import reverse

from dagda import days
from journal.models import Profile
from trackers.meals.models import Food, Meal, MealItem, Nutrition
from trackers.meals.views import (
    RING_GAP,
    day_strip,
    gauges,
    left_to_go,
    meal_lines,
    ring,
    seven_seg,
    week_glance,
)

pytestmark = pytest.mark.django_db


def _meal(day, grams=100):
    food = Food.objects.create(name="Oats", kcal=380, protein_g=13, carbs_g=60, fat_g=7)
    meal = Meal.objects.create(date=day, meal_type=Meal.Type.BREAKFAST)
    MealItem.objects.create(meal=meal, food=food, grams=grams)
    return meal


def test_strip_has_the_selected_day_in_the_middle():
    today = date(2026, 12, 4)
    _meal(date(2026, 12, 2))
    days = day_strip(date(2026, 12, 3), today)
    assert [d["date"].day for d in days] == [30, 1, 2, 3, 4, 5, 6]
    assert days[3]["selected"] and not days[3]["today"]
    assert days[4]["today"]
    assert [d["filled"] for d in days] == [False, False, True, False, False, False, False]


def test_gauges_fill_towards_the_targets_and_show_going_over():
    total = Nutrition(kcal=1000, protein_g=150, carbs_g=375, fat_g=0)
    rows = {
        g["key"]: g for g in gauges(total, {"kcal": 2000, "protein": 150, "carbs": 250, "fat": 70})
    }
    assert list(rows) == ["kcal", "carbs", "fat", "protein"]
    lit = {k: sum(s["lit"] for s in g["segments"]) for k, g in rows.items()}
    assert lit == {"kcal": 6, "carbs": 12, "fat": 0, "protein": 12}
    # under the target the scale runs 0 to target and nothing is red
    assert [(t["label"], t["pos"], t["goal"]) for t in rows["kcal"]["ticks"]] == [
        (400, 20, False),
        (800, 40, False),
        (1200, 60, False),
        (1600, 80, False),
        (2000, 100, True),
    ]
    assert not any(s["over"] for s in rows["protein"]["segments"])
    # 150% of target: the goal tick moves down to two thirds, the top third turns red
    assert rows["carbs"]["percent"] == 150
    # one more number per 20% over: 120% and 140% (150% isn't a step, so no number at the top)
    goal = [t for t in rows["carbs"]["ticks"] if t["goal"]][0]
    assert goal["pos"] == 66.67
    assert [t["label"] for t in rows["carbs"]["ticks"]] == [50, 100, 150, 200, 250, 300, 350]
    assert rows["carbs"]["ticks"][-1]["pos"] == 93.33
    assert [s["over"] for s in rows["carbs"]["segments"]] == [True] * 4 + [False] * 8


def test_gauge_top_segment_fills_part_way():
    (kcal, *_rest) = gauges(
        Nutrition(kcal=250, protein_g=0, carbs_g=0, fat_g=0),
        {"kcal": 2000, "protein": 1, "carbs": 1, "fat": 1},
    )
    fills = [s["fill"] for s in reversed(kcal["segments"])]  # bottom first
    assert fills[:3] == [100, 50, 0]


def test_seven_segment_totals():
    digits = seven_seg(42, 3)
    lit = ["".join(n for n, seg in zip("abcdefg", d, strict=True) if seg["on"]) for d in digits]
    assert lit == ["", "bcfg", "abdeg"]
    assert [
        "".join(n for n, seg in zip("abcdefg", d, strict=True) if seg["on"])
        for d in seven_seg(12345, 4)
    ] == ["abcdfg"] * 4


def test_ring_arcs_add_up_and_follow_on():
    arcs = ring(Nutrition(kcal=100, protein_g=10, carbs_g=10, fat_g=0))
    assert [(a["name"], a["share"]) for a in arcs] == [("protein", 50), ("carbs", 50), ("fat", 0)]
    # two segments, each shortened to leave a small break, starting just past 12 o'clock
    assert arcs[0]["dash"] == 50 - RING_GAP and arcs[2]["dash"] == 0
    assert arcs[0]["offset"] == 25 - RING_GAP / 2 and arcs[1]["offset"] == 75 - RING_GAP / 2


def test_day_page(logged_in):
    today = days.today()
    _meal(today)
    page = logged_in.get(reverse("meals:today")).content.decode()
    assert 'class="daystrip"' in page and "is-today" in page and 'aria-current="date"' in page
    assert page.count('class="gauge gauge-') == 4
    assert page.count('class="cell"') == 4 + 3 + 3 + 3
    assert 'class="ring"' in page and "Oats" in page
    assert "This week" in page and page.count('class="week-day') == 7
    assert "Left today" in page and "Quick add" not in page and "Add meal" in page
    # on Fold and phone the right third opens from the info key as a drawer
    assert 'data-side-toggle aria-controls="meals-side"' in page and "data-side-close" not in page
    prev = (today - timedelta(days=1)).isoformat()
    assert f'hx-get="{reverse("meals:day", args=[prev])}"' in page


def test_targets_are_set_in_settings(logged_in, user):
    logged_in.post(
        reverse("settings"),
        {
            "kcal_target": "2400",
            "protein_target_g": "180",
            "carbs_target_g": "",
            "fat_target_g": "80",
        },
    )
    profile = Profile.objects.get(user=user)
    assert (
        profile.kcal_target,
        profile.protein_target_g,
        profile.carbs_target_g,
        profile.fat_target_g,
    ) == (2400, 180, 250, 80)
    assert 'value="2400"' in logged_in.get(reverse("settings")).content.decode()


class _Item:
    def __init__(self, name, kcal):
        self.display_name, self.amount_label, self._kcal = name, "", kcal

    def nutrition(self):
        return Nutrition(kcal=self._kcal)


class _Group:
    def __init__(self, dish, items):
        self.dish, self.items = dish, items

    def nutrition(self):
        return Nutrition(kcal=sum(i._kcal for i in self.items))


class _Dish:
    name = "Rice bowl"


def _rice_bowl(n=6):
    kcals = [260, 248, 28, 8, 6, 4][:n]
    names = ["rice", "chicken", "broccoli", "soy", "oil", "chilli"][:n]
    return _Group(_Dish(), [_Item(nm, k) for nm, k in zip(names, kcals, strict=True)])


def _render(lines):
    return [(line["kind"], line["name"], round(line["kcal"])) for line in lines]


def test_meal_lines_show_everything_that_fits():
    lines = meal_lines([_rice_bowl(4)])
    assert [line["name"] for line in lines] == ["Rice bowl", "rice", "chicken", "broccoli", "soy"]


def test_meal_lines_collapse_a_big_dish_to_its_largest_ingredients():
    assert _render(meal_lines([_rice_bowl(6)])) == [
        ("dish", "Rice bowl", 554),
        ("dish-item", "rice", 260),
        ("dish-item", "chicken", 248),
        ("dish-item", "broccoli", 28),
        ("dish-others", "Others", 18),
    ]


def test_meal_lines_make_room_for_loose_entries():
    beer = _Group(None, [_Item("Beer", 180)])
    assert _render(meal_lines([_rice_bowl(6), beer])) == [
        ("dish", "Rice bowl", 554),
        ("dish-item", "rice", 260),
        ("dish-item", "chicken", 248),
        ("dish-others", "Others", 46),
        ("item", "Beer", 180),
    ]


def test_meal_lines_sum_extra_loose_entries_into_others():
    loose = [_Group(None, [_Item(f"food {k}", k)]) for k in (10, 50, 20, 40, 30, 60)]
    assert _render(meal_lines(loose)) == [
        ("item", "food 50", 50),
        ("item", "food 40", 40),
        ("item", "food 30", 30),
        ("item", "food 60", 60),
        ("others", "Others", 30),
    ]


TARGETS = {"kcal": 2000, "protein": 150, "carbs": 250, "fat": 70}


def test_left_to_go_counts_down_and_shows_going_over():
    left = left_to_go(Nutrition(kcal=1500, protein_g=100, carbs_g=260, fat_g=30), TARGETS)
    assert {r["key"]: round(r["left"]) for r in left["rows"]} == {
        "kcal": 500, "carbs": -10, "fat": 40, "protein": 50,
    }  # fmt: skip


@pytest.mark.django_db
def test_week_glance_has_the_strip_days_with_bars():
    today = days.today()
    _meal(today)
    glance = week_glance(today, TARGETS)
    assert len(glance) == 7 and glance[3]["selected"] and glance[3]["date"] == today
    assert [b["key"] for b in glance[3]["bars"]] == ["kcal", "carbs", "fat", "protein"]
    assert glance[3]["bars"][0]["height"] > 0 and glance[0]["bars"][0]["height"] == 0


def test_meal_card_opens_the_view_page(logged_in):
    meal = _meal(days.today())
    page = logged_in.get(reverse("meals:today")).content.decode()
    assert f'href="{reverse("meals:meal", args=[meal.pk])}"' in page
    assert reverse("meals:meal_edit", args=[meal.pk]) not in page


def test_meal_view_page(logged_in):
    day = date(2026, 12, 3)
    breakfast = _meal(day)
    lunch = Meal.objects.create(date=day, meal_type=Meal.Type.LUNCH, notes="At my desk")
    MealItem.objects.create(meal=lunch, food=Food.objects.get(), grams=200)
    page = logged_in.get(reverse("meals:meal", args=[breakfast.pk])).content.decode()
    assert "Oats" in page and "100 g" in page and 'class="ring"' in page
    assert page.count('class="srct-bar"') == 4  # one food, a cell per macro
    assert "Share of the day" in page and page.count('class="share-row') == 4
    assert reverse("meals:meal_edit", args=[breakfast.pk]) in page
    assert reverse("meals:meal_delete", args=[breakfast.pk]) in page
    # The drum shows both of the day's meals and turns on to lunch.
    assert page.count('class="daykey day') == 2
    # ...swapping the page in place (htmx) rather than loading it again.
    lunch_url = reverse("meals:meal", args=[lunch.pk])
    next_key = rf'href="{lunch_url}" hx-get="{lunch_url}" hx-target="#page"[^>]*"Next meal"'
    assert re.search(next_key, page)
    # Breakfast is 380 of the 2000 kcal default target.
    assert "19% of the day" in page
    lunch_page = logged_in.get(reverse("meals:meal", args=[lunch.pk])).content.decode()
    assert "At my desk" in lunch_page and 'aria-label="Previous meal"' in lunch_page
    assert logged_in.get(reverse("meals:meal", args=[9999])).status_code == 404


def test_meal_share_splits_the_day():
    from trackers.meals.views import meal_share

    meal = Nutrition(kcal=500, protein_g=40, carbs_g=50, fat_g=10)
    day = Nutrition(kcal=2500, protein_g=100, carbs_g=200, fat_g=50)
    targets = {"kcal": 2000, "protein": 150, "carbs": 250, "fat": 70}
    kcal, carbs, fat, protein = meal_share(meal, day, targets)
    assert kcal["of_target"] == 25
    # Over target: the bar runs to the day's total and the target line sits short of the end.
    assert kcal["meal_w"] == 20 and kcal["rest_w"] == 80 and kcal["target_at"] == 80
    # Under target: the bar runs to the target.
    assert protein["meal_w"] == 26.7 and protein["target_at"] == 100


def test_meal_view_marks_the_biggest_source_of_each_macro(logged_in):
    meal = Meal.objects.create(date=date(2026, 12, 3), meal_type=Meal.Type.LUNCH)
    pasta = Food.objects.create(name="Pasta", kcal=150, protein_g=5, carbs_g=30, fat_g=1)
    mince = Food.objects.create(name="Mince", kcal=140, protein_g=21, carbs_g=0, fat_g=6)
    MealItem.objects.create(meal=meal, food=pasta, grams=200)  # 300 kcal, 10 P, 60 C, 2 F
    MealItem.objects.create(meal=meal, food=mince, grams=100)  # 140 kcal, 21 P, 0 C, 6 F
    page = logged_in.get(reverse("meals:meal", args=[meal.pk])).content.decode()
    tops = re.findall(r'<td class="c-(\w+) is-top">', page)
    assert sorted(tops) == ["carbs", "fat", "kcal", "protein"]
    rows = page.split("srct-amt")
    pasta_row, mince_row = rows[1], rows[2]
    assert pasta_row.count("is-top") == 2 and mince_row.count("is-top") == 2
    # Pasta gave 300 of the meal's 440 kcal; mince 21 of its 31 g of protein.
    assert "68%" in pasta_row and "68%" in mince_row


def test_macro_sources_crowns_one_food_on_a_tie():
    from trackers.meals.views import macro_sources

    n = Nutrition(kcal=100, protein_g=5, carbs_g=10, fat_g=2)
    groups = [{"dish": None, "rows": [{"n": n}, {"n": n}], "n": n + n}]
    columns = macro_sources(groups, n + n)
    a, b = groups[0]["rows"]
    assert [c["top"] for c in a["srcs"]] == [True] * 4 and not any(c["top"] for c in b["srcs"])
    assert [c["pct"] for c in b["srcs"]] == [50] * 4
    assert [c["key"] for c in columns] == ["kcal", "carbs", "fat", "protein"]


def test_raw_name_drops_empty_brackets():
    rice = Food.objects.create(name="Basmati rice (dry)", kcal=350, is_raw=True)
    meal = Meal.objects.create(date=date(2026, 12, 3), meal_type=Meal.Type.DINNER)
    item = MealItem.objects.create(meal=meal, food=rice, grams=80, cooked_grams=210)
    assert item.display_name == "Basmati rice"


def test_meal_view_foods_open_the_food_page(logged_in):
    meal = _meal(days.today())
    food = Food.objects.get()
    page = logged_in.get(reverse("meals:meal", args=[meal.pk])).content.decode()
    assert f'href="{reverse("meals:food", args=[food.pk])}"' in page


def test_food_portions_are_the_basis_then_usual_amounts():
    from trackers.meals.views import food_portions

    food = Food.objects.create(name="Oats", kcal=380, protein_g=13, carbs_g=60, fat_g=7)
    items = [MealItem(food=food, grams=g) for g in (59, 61, 60, 40, 40, 100)]
    portions = food_portions(food, items)
    # 100 g is the basis (not repeated); 60 g was used most, then 40 g.
    assert [p["label"] for p in portions] == ["100 g", "60 g", "40 g"]
    assert portions[1]["uses"] == 3 and round(portions[1]["n"].kcal) == 228


def test_food_page(logged_in):
    meal = _meal(days.today(), grams=60)
    food = Food.objects.get()
    url = reverse("meals:food", args=[food.pk])
    page = logged_in.get(url).content.decode()
    assert "Oats" in page and 'class="ring"' in page
    assert page.count('class="lcd fv-meter') == 3 and page.count('class="fv-srow') == 4
    assert page.count('class="fv-week') == 12
    assert f'href="{reverse("meals:meal", args=[meal.pk])}"' in page  # history row
    assert reverse("meals:food_edit", args=[food.pk]) in page
    assert reverse("meals:food_list") in page
    # The second portion key is the 60 g you had: 228 kcal, 11% of the 2000 target.
    page = logged_in.get(url + "?p=1").content.decode()
    assert "For 60 g" in page and "11% of your day" in page
    assert logged_in.get(url + "?p=x").status_code == 200
    assert logged_in.get(reverse("meals:food", args=[9999])).status_code == 404


def test_recipe_food_page_lists_ingredients(logged_in):
    from trackers.meals.models import RecipeItem

    oats = Food.objects.create(name="Oats", kcal=380, protein_g=13, carbs_g=60, fat_g=7)
    milk = Food.objects.create(name="Milk", kcal=50, protein_g=3.6, carbs_g=4.8, fat_g=1.8)
    recipe = Food.objects.create(name="Porridge", is_recipe=True, kcal=150)
    RecipeItem.objects.create(recipe=recipe, food=oats, grams=60)
    RecipeItem.objects.create(recipe=recipe, food=milk, grams=200)
    page = logged_in.get(reverse("meals:food", args=[recipe.pk])).content.decode()
    assert "Ingredients" in page and page.count('class="mvl-bar"') == 2
    assert reverse("meals:food", args=[oats.pk]) in page


def test_food_list_sorts_filters_and_shows_use(logged_in):
    _meal(days.today(), grams=60)  # Oats, used once
    Food.objects.create(name="Apple", kcal=52, carbs_g=14, is_estimate=True)
    Food.objects.create(name="Bread", kcal=250, carbs_g=48)
    url = reverse("meals:food_list")
    page = logged_in.get(url).content.decode()
    # Most used first, then by name.
    assert page.index("Oats") < page.index("Apple") < page.index("Bread")
    assert page.count('class="mvl-bar fl-bar"') == 3
    assert "To check" in page and "Most used" in page
    az = logged_in.get(url + "?s=az").content.decode()
    assert az.index("Apple") < az.index("Bread") < az.index("Oats")
    check = logged_in.get(url + "?f=check").content.decode()
    assert check.count("data-filter-item") == 1 and 'data-filter-item="apple"' in check
    assert reverse("meals:food", args=[Food.objects.get(name="Apple").pk]) in page


def test_food_edit_page_shows_lcd_boxes_and_what_saving_changes(logged_in):
    _meal(days.today())
    food = Food.objects.get()
    page = logged_in.get(reverse("meals:food_edit", args=[food.pk])).content.decode()
    assert "data-live-ring" in page and page.count('class="lcd fe-box fe-num') == 5
    assert 'value="380"' in page  # whole numbers without a trailing .0
    assert "As saved" in page and "meals that used it" in page
    assert "Save" in page and reverse("meals:food", args=[food.pk]) in page

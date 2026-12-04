from datetime import date, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from journal.models import Profile
from trackers.meals.models import Food, Meal, MealItem, Nutrition
from trackers.meals.views import day_strip, gauges, ring, seven_seg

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
    assert rows["kcal"]["ticks"] == [{"label": 1000, "pos": 50}, {"label": 2000, "pos": 100}]
    assert not any(s["over"] for s in rows["protein"]["segments"])
    # 150% of target: the goal tick moves down to two thirds, the top third turns red
    assert rows["carbs"]["percent"] == 150
    assert rows["carbs"]["ticks"][-1]["pos"] == 66.67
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
    assert arcs[0]["offset"] == 25 and arcs[1]["offset"] == 75


def test_day_page(logged_in):
    today = timezone.localdate()
    _meal(today)
    page = logged_in.get(reverse("meals:today")).content.decode()
    assert 'class="daystrip"' in page and "is-today" in page and 'aria-current="date"' in page
    assert page.count('class="gauge gauge-') == 4
    assert page.count('class="cell"') == 4 + 3 + 3 + 3
    assert 'class="ring"' in page and "Oats" in page
    assert "Common foods" in page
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

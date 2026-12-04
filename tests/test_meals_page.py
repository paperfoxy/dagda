from datetime import date, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from journal.models import Profile
from trackers.meals.models import Food, Meal, MealItem, Nutrition
from trackers.meals.views import day_strip, gauges, ring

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
    total = Nutrition(kcal=1000, protein_g=150, carbs_g=300, fat_g=0)
    rows = {
        g["key"]: g for g in gauges(total, {"kcal": 2000, "protein": 150, "carbs": 250, "fat": 70})
    }
    assert list(rows) == ["kcal", "carbs", "fat", "protein"]
    lit = {k: sum(s["lit"] for s in g["segments"]) for k, g in rows.items()}
    assert lit == {"kcal": 5, "carbs": 12, "fat": 0, "protein": 10}
    assert rows["carbs"]["percent"] == 120
    # segments run top first; the top two are the over-target zone
    assert [s["over"] for s in rows["kcal"]["segments"][:3]] == [True, True, False]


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

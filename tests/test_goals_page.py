"""Phase 9 Goals page (0.9.4): panels, weight goal, rest day, set a goal, kcal suggestion."""

from datetime import date, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from dagda import days
from trackers.goals import services
from trackers.goals.models import Goal, RestDay

pytestmark = pytest.mark.django_db


def _weighs():
    from trackers.weight.models import WeighIn

    now = timezone.now()
    for w in range(7):
        WeighIn.objects.create(measured_at=now - timedelta(weeks=6 - w), weight_kg=86 - w * 0.5)


def test_page_shows_a_panel_per_goal_in_groups(logged_in):
    page = logged_in.get(reverse("goals:page")).content.decode()
    for key in ("kcal", "protein", "carbs", "fat", "water", "steps", "active_min", "kcal_burned"):
        assert f"gl-k-{key}" in page
    assert "gl-k-gym_visits" in page and "gl-k-sleep" in page
    assert "at most 2,000 kcal a day" in page and "at least 4 visits a week" in page
    assert "gl-weight" not in page  # no weight goal yet
    assert "Make today a rest day" in page
    assert reverse("goals:page") in logged_in.get(reverse("dashboard")).content.decode()


def test_set_a_goal_from_the_page(logged_in):
    response = logged_in.post(reverse("goals:set"), {"metric": "protein", "target": "165"})
    assert response.status_code == 302
    assert services.target("protein") == 165
    assert services.goal_on("protein").starts_on == days.today()
    bad = logged_in.post(reverse("goals:set"), {"metric": "protein", "target": "lots"}, follow=True)
    assert "Pick a goal and type a number" in bad.content.decode()
    assert services.target("protein") == 165


def test_weight_goal_needs_a_date_and_shows_on_goals_and_body(logged_in):
    _weighs()
    due = (date.today() + timedelta(weeks=12)).isoformat()
    page = logged_in.post(
        reverse("goals:set"), {"metric": "weight", "target": "80"}, follow=True
    ).content.decode()
    assert "needs a date" in page
    logged_in.post(reverse("goals:set"), {"metric": "weight", "target": "80", "due": due})
    assert services.goal_on("weight").period == Goal.Period.BY
    page = logged_in.get(reverse("goals:page")).content.decode()
    assert "gl-weight" in page and "kg to go" in page
    body = logged_in.get(reverse("body")).content.decode()
    assert "Weight goal" in body and "gl-target" in body
    logged_in.post(reverse("goals:stop", args=["weight"]))
    assert services.goal_on("weight") is None


def test_rest_day_key_toggles_today(logged_in):
    today = days.today().isoformat()
    logged_in.post(reverse("goals:rest"), {"day": today, "rest": "1"})
    assert RestDay.objects.filter(day=today).exists()
    assert "Rest day: on" in logged_in.get(reverse("goals:page")).content.decode()
    logged_in.post(reverse("goals:rest"), {"day": today, "rest": "0"})
    assert not RestDay.objects.exists()


def test_use_the_kcal_suggestion(logged_in):
    logged_in.post(reverse("goals:use_kcal"), {"kcal": "1850"})
    assert services.target("kcal") == 1850
    logged_in.post(reverse("goals:use_kcal"), {"kcal": "200"})  # out of range: ignored
    assert services.target("kcal") == 1850


def test_settings_no_longer_holds_goals(logged_in):
    page = logged_in.get(reverse("settings")).content.decode()
    assert 'id="st-goals"' in page and reverse("goals:page") in page
    for name in ("kcal_target", "steps_goal", "water_goal_ml", "sleep_goal_h"):
        assert f'name="{name}"' not in page

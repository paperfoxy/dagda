from datetime import time, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import Widget
from agent.registry import registry
from trackers.exercise import services as exercise
from trackers.meals import services as meals
from trackers.meals.services import FoodValues, ItemData

pytestmark = pytest.mark.django_db


def _page(client):
    return client.get(reverse("dashboard")).content.decode()


def test_every_tracker_has_a_card_with_the_log_box(logged_in):
    page = _page(logged_in)
    assert "What happened?" in page
    for tracker in registry.enabled():
        assert f"widget-{tracker.slug}" in page
    assert "Nothing logged yet today." in page
    assert "No workouts yet." in page


def test_meals_card_shows_todays_totals(logged_in):
    meals.save_food("Oats", FoodValues(kcal=380, protein_g=13), estimate=False)
    meals.log_meal(
        day=timezone.localdate(),
        meal_type="breakfast",
        at=time(8, 0),
        items=[ItemData(food="Oats", grams=50)],
    )
    page = _page(logged_in)
    assert "190" in page and "Breakfast" in page


def test_exercise_card_counts_this_weeks_sessions(logged_in):
    today = timezone.localdate()
    exercise.log_workout(
        day=today,
        name="Push",
        exercises=[("Bench", [exercise.SetData(reps=8, weight_kg=60)])],
        duration_seconds=45 * 60,
    )
    page = _page(logged_in)
    assert "Push" in page
    assert '1</strong><span class="muted small">session</span>' in page
    assert "45</strong>" in page


def test_last_workout_before_this_week(logged_in):
    today = timezone.localdate()
    exercise.log_workout(
        day=today - timedelta(days=today.weekday() + 3),
        name="Legs",
        exercises=[("Squat", [exercise.SetData(reps=5, weight_kg=80)])],
    )
    page = _page(logged_in)
    assert "Last:</span> Legs" in page and "?from=dashboard" in page


def test_a_broken_card_does_not_break_the_dashboard(logged_in, monkeypatch):
    tracker = registry.get("meals")

    def boom(request, today):
        raise RuntimeError("broken")

    monkeypatch.setattr(tracker, "dashboard_widget", boom)
    page = _page(logged_in)
    assert "widget-meals" not in page
    assert "widget-exercise" in page


def test_default_widget_is_none():
    from agent.contract import Tracker

    class Bare(Tracker):
        slug = "bare"
        description = "x"

        def tools(self):
            return []

    assert Bare().dashboard_widget(None, timezone.localdate()) is None
    assert Widget("t.html", "/").context == {}


def test_meals_card_shows_gauges_and_comes_first(logged_in):
    page = _page(logged_in)
    assert 'class="meals-widget"' in page and "gauge-kcal" in page
    assert page.index("widget-meals") < page.index("widget-exercise")

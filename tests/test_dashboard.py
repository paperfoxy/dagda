from datetime import time, timedelta

import pytest
from django.urls import reverse

from agent.contract import Widget
from agent.registry import registry
from dagda import days
from trackers.exercise import services as exercise
from trackers.meals import services as meals
from trackers.meals.services import FoodValues, ItemData

pytestmark = pytest.mark.django_db


def _page(client):
    return client.get(reverse("dashboard")).content.decode()


# Trackers with no card of their own: Weight's card is the Body card, which shows sleep
# too; Water's strip sits on the Meals card and steps fill the Activity rings (Ben, 6 Dec).
# Calendar's card arrives in 0.7.5, from the mock Ben picks.
NO_CARD = {"water", "sleep", "steps", "calendar"}


def test_every_tracker_has_a_card_with_the_log_box(logged_in):
    page = _page(logged_in)
    assert "What happened?" in page
    enabled = {t.slug for t in registry.enabled()}
    for tracker in registry.enabled():
        if tracker.slug in NO_CARD:
            assert f"widget-{tracker.slug}" not in page
        elif tracker.dashboard_inside in enabled:
            # Gym sits inside the Activity card, not on a card of its own (Ben, 5 Dec).
            assert f"widget-{tracker.slug}" not in page
        else:
            assert f"widget-{tracker.slug}" in page
    assert "Gym visits: 0 of 4 this week" in page


def test_meals_card_shows_todays_totals(logged_in):
    meals.save_food("Oats", FoodValues(kcal=380, protein_g=13), estimate=False)
    meals.log_meal(
        day=days.today(),
        meal_type="breakfast",
        at=time(8, 0),
        items=[ItemData(food="Oats", grams=50)],
    )
    page = _page(logged_in)
    assert "kcal: 190" in page  # the gauge reads the day's total


def test_exercise_card_lights_a_lamp_per_gym_visit(logged_in):
    today = days.today()
    exercise.log_workout(
        day=today,
        name="Push",
        exercises=[("Bench", [exercise.SetData(reps=8, weight_kg=60)])],
        duration_seconds=45 * 60,
    )
    page = _page(logged_in)
    assert "Gym visits: 1 of 4 this week" in page
    assert page.count('class="lamp lit"') == 1
    assert "Last push: today" in page and "Last pull: never" in page
    assert "hm-push" in page  # today's heatmap cell takes the push colour


def test_exercise_card_counts_days_since_an_older_workout(logged_in):
    today = days.today()
    exercise.log_workout(
        day=today - timedelta(days=today.weekday() + 3),
        name="Legs",
        exercises=[("Squat", [exercise.SetData(reps=5, weight_kg=80)])],
    )
    page = _page(logged_in)
    assert f"Last legs: {today.weekday() + 3} days ago" in page
    assert "Gym visits: 0 of 4 this week" in page  # the 4-week count left the card


def test_a_broken_card_does_not_break_the_dashboard(logged_in, monkeypatch):
    tracker = registry.get("meals")

    def boom(request, today):
        raise RuntimeError("broken")

    monkeypatch.setattr(tracker, "dashboard_widget", boom)
    page = _page(logged_in)
    assert "widget-meals" not in page
    assert "widget-activity" in page


def test_default_widget_is_none():
    from agent.contract import Tracker

    class Bare(Tracker):
        slug = "bare"
        description = "x"

        def tools(self):
            return []

    assert Bare().dashboard_widget(None, days.today()) is None
    assert Widget("t.html", "/").context == {}


def test_meals_card_shows_gauges_and_comes_first(logged_in):
    page = _page(logged_in)
    assert 'class="meals-widget' in page and "gauge-kcal" in page
    assert page.index("widget-meals") < page.index("widget-activity")


def test_dashboard_cards_leak_no_template_comments(logged_in):
    assert "{#" not in logged_in.get("/").content.decode()


def test_activity_card_holds_rings_heatmap_gym_and_out(logged_in):
    page = _page(logged_in)
    assert 'class="acd"' in page
    assert "Today&#x27;s rings" in page or "Today's rings" in page
    assert "over the last 4 weeks" in page
    assert ">Gym</h3>" in page and ">Out and about</h3>" in page
    assert "0 minutes out today" in page
    assert "{#" not in page

import io
from datetime import UTC, datetime

import pytest
from django.core.management import CommandError, call_command
from django.urls import reverse

from journal.models import Clarification, Entry
from trackers.activity.models import Activity
from trackers.exercise.models import Workout
from trackers.meals.models import Food, Meal, RecipeRating
from trackers.steps.models import StepDay

# The demo is built back from "now", and how much of today is filled depends on the time
# of day, so a real clock made the counts below drift (50 meals at 11:00, more in the
# evening). Seed from a fixed evening instead.
FIXED_NOW = datetime(2026, 12, 5, 21, 0, tzinfo=UTC)


@pytest.fixture
def seeded(db):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("journal.demo.timezone.now", lambda: FIXED_NOW)
        call_command("seed_demo", days=28, stdout=io.StringIO())


def test_fills_every_tracker(seeded):
    assert Meal.objects.count() > 50
    assert Workout.objects.count() > 5
    assert Activity.objects.count() > 3
    assert StepDay.objects.count() >= 28
    assert Food.objects.filter(is_recipe=True).exists()
    assert Clarification.objects.filter(status="open").count() == 2
    statuses = {e.status for e in Entry.objects.prefetch_related("jobs")}
    assert {"done", "needs_input"} <= statuses


def test_backdates_rows(seeded):
    first = Entry.objects.order_by("created_at").first()
    last = Entry.objects.order_by("created_at").last()
    assert (last.created_at - first.created_at).days >= 20
    assert all(r.created_at < last.created_at for r in RecipeRating.objects.all())


def test_refuses_a_database_with_data(db):
    Food.objects.create(name="Real food")
    with pytest.raises(CommandError, match="already has data"):
        call_command("seed_demo", days=3, stdout=io.StringIO())
    assert not Meal.objects.exists()


def test_pages_load_with_demo_data(seeded, client):
    from django.contrib.auth import get_user_model

    client.force_login(get_user_model().objects.get(username="demo"))
    for name in ("dashboard", "meals:today", "exercise:workout_list", "history", "settings"):
        assert client.get(reverse(name)).status_code == 200, name
    entry = Entry.objects.first()
    assert client.get(entry.get_absolute_url()).status_code == 200

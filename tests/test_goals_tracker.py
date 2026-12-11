"""Phase 9 brigit tools (0.9.5): set_goal, stop_goal, rest_day, find_goals, undo."""

from datetime import date, datetime, timedelta

import pytest
from django.utils import timezone

from agent.contract import ToolContext
from agent.registry import registry
from journal import queue
from journal.models import Entry
from trackers.goals import services
from trackers.goals.models import Goal, RestDay
from trackers.goals.tracker import GoalsTracker

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 10, 12, 0)  # Thursday
TODAY = date(2026, 12, 10)


def _ctx(text):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=timezone.make_aware(NOW))
    entry.refresh_from_db()
    return ToolContext(now=timezone.make_aware(NOW), entry=entry)


def _run(name, ctx, **arguments):
    tool = next(t for t in GoalsTracker().tools() if t.name == name)
    return tool.handler(ctx, tool.args.model_validate(arguments))


def test_goals_is_always_on(settings):
    settings.DAGDA_TRACKERS = ["meals"]
    assert {t.slug for t in registry.enabled()} == {"meals", "goals"}


def test_set_goal_from_a_coming_day_and_undo():
    ctx = _ctx("aim for 160g protein from Monday")
    result = _run("set_goal", ctx, goal="protein", target=160, from_date="monday")
    assert result.ok and "from Mon 14 Dec" in result.message
    assert services.target("protein", TODAY + timedelta(days=4)) == 160
    assert services.target("protein", TODAY + timedelta(days=3)) == 150
    assert queue._remove_records(ctx.entry) >= 1
    assert services.target("protein", TODAY + timedelta(days=10)) == 150


def test_undo_puts_back_the_goal_that_was_replaced():
    services.set_goal("water", 3000, from_day=TODAY - timedelta(days=5))
    ctx = _ctx("water goal 2800ml")
    assert _run("set_goal", ctx, goal="water", target=2800).ok
    assert services.target("water", TODAY) == 2800
    queue._remove_records(ctx.entry)
    assert services.target("water", TODAY) == 3000
    assert services.goal_on("water", TODAY).ends_on is None


def test_a_number_never_typed_is_refused():
    result = _run("set_goal", _ctx("I want more protein"), goal="protein", target=180)
    assert not result.ok and "ask_user" in result.message
    assert not Goal.objects.exists()


def test_unknown_goal_and_past_start_are_refused():
    with pytest.raises(ValueError):
        _run("set_goal", _ctx("happiness 10"), goal="happiness", target=10)
    result = _run(
        "set_goal",
        _ctx("2000 kcal from 2026-12-01"),
        goal="kcal",
        target=2000,
        from_date="2026-12-01",
    )
    assert not result.ok


def test_weight_goal_needs_a_date():
    from trackers.weight.models import WeighIn

    WeighIn.objects.create(measured_at=timezone.make_aware(NOW - timedelta(days=1)), weight_kg=84)
    ctx = _ctx("get to 80kg by 2027-04-01")
    assert not _run("set_goal", ctx, goal="weight", target=80).ok
    result = _run("set_goal", ctx, goal="weight", target=80, by_date="2027-04-01")
    assert result.ok and "80 kg by 01 Apr 2027" in result.message
    assert services.goal_on("weight", TODAY).direction == "at_most"


def test_stop_goal_and_rest_day_and_find():
    services.set_goal("steps", 12000, from_day=TODAY - timedelta(days=3))
    ctx = _ctx("drop the steps goal, and I'm ill today")
    assert "Back to the usual Steps: at least 10000" in _run("stop_goal", ctx, goal="steps").message
    assert _run("rest_day", ctx, note="ill").ok
    assert RestDay.objects.get().source_entry == ctx.entry
    found = _run("find_goals", ctx).data["goals"]
    assert any(line.startswith("Protein: at least 150 g a day (streak") for line in found)
    records = [r.label for r in GoalsTracker().entry_records(ctx.entry)]
    assert "Rest day Thu 10 Dec" in records
    assert GoalsTracker().undo_entry(ctx.entry) == 1

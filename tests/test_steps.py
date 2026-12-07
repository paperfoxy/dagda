from datetime import date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from dagda import days
from journal.models import Entry, Job
from trackers.activity.overview import day_rings
from trackers.activity.page import week_steps
from trackers.steps import services
from trackers.steps.models import StepDay
from trackers.steps.tracker import StepsTracker

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 6, 21, 0)
TODAY = date(2026, 12, 6)


def _ctx(text):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=timezone.make_aware(NOW))
    entry.refresh_from_db()
    return ToolContext(now=timezone.make_aware(NOW), entry=entry)


def _run(name, ctx, **arguments):
    tool = next(t for t in StepsTracker().tools() if t.name == name)
    return tool.handler(ctx, tool.args.model_validate(arguments))


def test_a_typed_total_sets_the_day_and_a_second_replaces_it():
    result = _run("log_steps", _ctx("8,500 steps today"), count=8500)
    assert result.ok, result.message
    assert services.on(TODAY) == 8500
    result = _run("log_steps", _ctx("actually 9.2k steps"), count=9200)
    assert result.ok, result.message
    assert StepDay.objects.count() == 1 and services.on(TODAY) == 9200


def test_yesterday():
    result = _run("log_steps", _ctx("12000 steps yesterday"), count=12000, date="yesterday")
    assert result.ok, result.message
    assert services.on(TODAY - timedelta(days=1)) == 12000


def test_a_made_up_count_is_refused():
    result = _run("log_steps", _ctx("went for a long walk"), count=6000)
    assert not result.ok and "ask_user" in result.message
    assert not StepDay.objects.exists()


def test_the_phones_count_wins():
    StepDay.objects.create(day=TODAY, count=10432, source="device")
    result = _run("log_steps", _ctx("8,500 steps today"), count=8500)
    assert result.ok and "Not saved" in result.message
    assert services.on(TODAY) == 10432
    # A typed total from before the phone sent its count is kept but no longer shown.
    StepDay.objects.create(day=TODAY - timedelta(days=1), count=5000, source="typed")
    StepDay.objects.create(day=TODAY - timedelta(days=1), count=7000, source="device")
    assert services.per_day(TODAY - timedelta(days=1), TODAY) == {
        TODAY - timedelta(days=1): 7000,
        TODAY: 10432,
    }


def test_undo_and_stop():
    ctx = _ctx("8500 steps")
    _run("log_steps", ctx, count=8500)
    tracker = StepsTracker()
    assert [r.label for r in tracker.entry_records(ctx.entry)] == ["8,500 steps on Sun 06 Dec"]
    job = Job.objects.create(entry=ctx.entry, kind="task", tracker="steps")
    tracker.claim_records(ctx.entry, job)
    assert tracker.undo_job(job) == 1
    assert not StepDay.objects.exists()


def test_find_and_delete():
    _run("log_steps", _ctx("8500 steps"), count=8500)
    phone = StepDay.objects.create(day=TODAY - timedelta(days=1), count=7000, source="device")
    found = _run("find_steps", _ctx("how many steps"))
    assert len(found.data["steps"]) == 2
    assert not _run("delete_steps", _ctx("delete"), step_day_id=phone.pk).ok
    typed = StepDay.objects.get(source="typed")
    assert _run("delete_steps", _ctx("delete"), step_day_id=typed.pk).ok
    assert list(StepDay.objects.all()) == [phone]


def test_activity_ring_and_panel_show_steps():
    monday = TODAY - timedelta(days=TODAY.weekday())
    StepDay.objects.create(day=monday, count=11000, source="device")
    StepDay.objects.create(day=monday + timedelta(days=1), count=4000, source="typed")
    rings = day_rings(monday, TODAY, None)
    assert rings[0]["vals"]["steps"] == 11000 and rings[2]["vals"]["steps"] is None
    panel = week_steps(monday, TODAY)
    assert [d["n"] for d in panel["days"][:3]] == [11000, 4000, None]
    assert panel["days"][0]["hit"] and panel["days"][0]["pc"] == 100
    assert panel["avg"] == 7500


def test_activity_page_with_steps(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("ben", password="x"))
    StepDay.objects.create(day=days.today(), count=8765, source="typed")
    page = client.get(reverse("activity_overview")).content.decode()
    assert "8.8k" in page and "No steps this week" not in page


def test_hourly_page(client, django_user_model, settings):
    from trackers.steps.models import StepBucket

    settings.TIME_ZONE = "UTC"
    client.force_login(django_user_model.objects.create_user("ben", password="x"))
    day = date(2026, 12, 4)
    for hour, n in ((8, 1200), (8, 300), (13, 4000), (23, 5000)):
        start = timezone.make_aware(datetime(2026, 12, 4, hour, 0 if n != 300 else 15))
        StepBucket.objects.create(
            day=day, start=start, end=start + timedelta(minutes=15), count=n, external_key=f"k{n}"
        )
    StepDay.objects.create(day=day, count=10500, source="device")
    assert services.hourly(day)[3] == 1500 and services.hourly(day)[18] == 5000
    page = client.get(reverse("steps:day", args=["2026-12-04"])).content.decode()
    assert "10,500" in page and "goal 23:" in page and "13:00" in page
    assert client.get(reverse("steps:day", args=["nope"])).status_code == 404
    typed = client.get(reverse("steps:day", args=["2026-12-03"])).content.decode()
    assert "No steps for this day yet" in typed
    overview = client.get(reverse("activity_overview")).content.decode()
    assert reverse("steps:today") in overview


def test_resettle_migration(django_user_model, settings):
    import importlib

    from django.apps import apps

    from trackers.steps.models import StepBucket

    settings.TIME_ZONE = "UTC"
    mig = importlib.import_module("trackers.steps.migrations.0003_resettle_spread_days")
    for q in range(24):  # an even day filed the old way: 00-05 on the day before
        start = timezone.make_aware(datetime(2026, 12, 5, q, 0))
        StepBucket.objects.create(
            day=date(2026, 12, 4) if q < 5 else date(2026, 12, 5),
            start=start,
            end=start + timedelta(hours=1),
            count=400,
            external_key=f"q{q}",
        )
    StepDay.objects.create(day=date(2026, 12, 4), count=2000, source="device")
    StepDay.objects.create(day=date(2026, 12, 5), count=7600, source="device")
    mig.resettle(apps, None)
    assert services.on(date(2026, 12, 5)) == 9600 and services.on(date(2026, 12, 4)) is None

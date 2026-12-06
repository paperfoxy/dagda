from datetime import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from journal.models import Clarification, Entry, Job, Profile
from trackers.sleep import services
from trackers.sleep.models import Night
from trackers.sleep.tracker import SleepTracker

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 6, 9, 0)


def _ctx(text):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=timezone.make_aware(NOW))
    entry.refresh_from_db()
    return ToolContext(now=timezone.make_aware(NOW), entry=entry)


def _run(name, ctx, **arguments):
    tool = next(t for t in SleepTracker().tools() if t.name == name)
    return tool.handler(ctx, tool.args.model_validate(arguments))


def _local(moment):
    return timezone.localtime(moment).strftime("%d %H:%M")


def test_slept_11_till_7_counts_to_the_wake_day():
    result = _run("log_night", _ctx("slept 11 till 7"), asleep_time="23:00", woke_time="07:00")
    assert result.ok, result.message
    n = Night.objects.get()
    assert _local(n.asleep_at) == "05 23:00" and _local(n.woke_at) == "06 07:00"
    assert n.minutes == 480 and n.length == "8 h"
    assert n.day == NOW.date()
    assert services.on(NOW.date()) == n


def test_hours_with_a_wake_time():
    result = _run(
        "log_night",
        _ctx("about 6.5 hours, woke at 6:45, rough"),
        woke_time="06:45",
        hours=6.5,
        quality="rough",
    )
    assert result.ok, result.message
    n = Night.objects.get()
    assert _local(n.asleep_at) == "06 00:15" and "(rough)" in result.message


def test_made_up_times_are_refused():
    result = _run("log_night", _ctx("bad night, about 5 hours"), woke_time="07:00", hours=5)
    assert not result.ok and "woke_time" in result.message and "ask_user" in result.message
    result = _run("log_night", _ctx("woke at 7"), woke_time="07:00")
    assert not result.ok and "ask_user" in result.message
    assert not Night.objects.exists()


def test_an_answer_gives_the_time():
    ctx = _ctx("bad night, about 5 hours")
    job = Job.objects.create(entry=ctx.entry, kind=Job.Kind.TASK, tracker="sleep")
    Clarification.objects.create(
        job=job, question="When did you wake up?", answer="half 7", status="answered"
    )
    ctx = ToolContext(now=ctx.now, entry=ctx.entry, job=job)
    assert _run("log_night", ctx, woke_time="07:30", hours=5).ok


def test_a_wake_time_still_to_come_is_refused():
    result = _run("log_night", _ctx("slept 11 till 10"), asleep_time="23:00", woke_time="10:00")
    assert not result.ok and "still to come" in result.message


def test_find_update_delete_and_undo():
    ctx = _ctx("slept 11 till 7, no, 11.30 till 7")
    _run("log_night", ctx, asleep_time="23:00", woke_time="07:00")
    n = Night.objects.get()
    assert f"[id {n.pk}]" in _run("find_nights", ctx).data["nights"][0]
    assert _run("update_night", ctx, night_id=n.pk, asleep_time="23:30").ok
    n.refresh_from_db()
    assert n.minutes == 450
    assert services.undo_entry(ctx.entry) == 1
    _run("log_night", ctx, asleep_time="23:00", woke_time="07:00")
    assert _run("delete_night", ctx, night_id=Night.objects.get().pk).ok
    assert not Night.objects.exists()


def test_sleep_goal_in_settings(logged_in, user):
    response = logged_in.post(reverse("settings"), {"sleep_goal_h": "7.5"})
    assert response.status_code == 302
    assert Profile.objects.get(user=user).sleep_goal_h == 7.5
    assert 'name="sleep_goal_h"' in logged_in.get(reverse("settings")).content.decode()

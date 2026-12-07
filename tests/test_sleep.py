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
    assert services.on(NOW.date()).pieces == [n]


def test_naps_and_evening_sleep():
    """Ben (7 Dec): sleep ending 18:00 to 14:00 is part of the next morning's night;
    ending 14:00 to 18:00 it is a nap on its own day. "2030" counts as a typed 20:30."""
    result = _run(
        "log_night",
        _ctx("napped 2030 to 2330 yesterday"),
        asleep_time="20:30",
        woke_time="23:30",
        date="yesterday",
    )
    assert result.ok, result.message
    evening = Night.objects.get()
    assert evening.day == NOW.date() and not evening.is_nap
    assert "Night to" in services.describe(evening)
    afternoon = Night.objects.create(
        asleep_at=evening.asleep_at.replace(hour=14), woke_at=evening.asleep_at.replace(hour=15)
    )
    assert afternoon.is_nap and "Nap on" in services.describe(afternoon)
    assert services.on(NOW.date()).hours == 3.0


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


def test_the_hours_number_is_not_also_a_wake_time():
    """Review 4 P4: "slept 8 hours" gave 8, which also passed as an 08:00 wake time."""
    result = _run("log_night", _ctx("slept 8 hours"), woke_time="08:00", hours=8)
    assert not result.ok and "woke_time" in result.message
    ok = _run("log_night", _ctx("slept 7 and a half hours, up at 7"), woke_time="07:00", hours=7.5)
    assert ok.ok, ok.message


def test_hours_are_time_asleep_without_awake_stages():
    """Ben, 6 Dec: sleep counts time asleep; phone stages arrive as codes, kept as names."""
    from trackers.sleep.models import stage_name

    assert stage_name("4") == "light" and stage_name("1") == "awake"
    woke = timezone.make_aware(datetime(2026, 12, 6, 7, 0))
    n = Night.objects.create(
        asleep_at=woke - timezone.timedelta(hours=8),
        woke_at=woke,
        source="device",
        stages=[
            {
                "stage": "awake",
                "start": "2026-12-06T03:00:00+00:00",
                "end": "2026-12-06T03:30:00+00:00",
            }
        ],
    )
    assert n.in_bed_minutes == 480 and n.minutes == 450 and n.hours == 7.5


def test_the_body_card_shows_only_a_night_that_ended_today(logged_in):
    Night.objects.create(
        asleep_at=timezone.make_aware(datetime(2026, 11, 20, 23, 0)),
        woke_at=timezone.make_aware(datetime(2026, 11, 21, 7, 0)),
    )
    from trackers.weight.tracker import WeightTracker

    widget = WeightTracker().dashboard_widget(None, NOW.date())
    assert widget.context["last"] is None

"""Calendar (Phase 7, 0.7.1): typed events, Ben's 7 Dec answers."""

from datetime import date, datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from agent import prompts
from agent.contract import ToolContext
from agent.dates import AmbiguousDate, resolve_event_date
from journal.models import Clarification, Entry, Job
from trackers.calendar import services
from trackers.calendar.models import Event
from trackers.calendar.tracker import CalendarTracker

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 7, 10, 0)  # Monday
MON = date(2026, 12, 7)


def _ctx(text, now=NOW):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=timezone.make_aware(now))
    entry.refresh_from_db()
    return ToolContext(now=timezone.make_aware(now), entry=entry)


def _answered(ctx, answer):
    job = Job.objects.create(entry=ctx.entry, kind=Job.Kind.TASK, tracker="calendar")
    Clarification.objects.create(job=job, question="?", answer=answer, status="answered")
    return ToolContext(now=ctx.now, entry=ctx.entry, job=job)


def _run(name, ctx, **arguments):
    tool = next(t for t in CalendarTracker().tools() if t.name == name)
    try:
        return tool.handler(ctx, tool.args.model_validate(arguments))
    except ValueError as exc:  # the runner turns these into ok: false
        return type("R", (), {"ok": False, "message": str(exc)})()


def _local(moment):
    return timezone.localtime(moment).strftime("%a %d %H:%M")


# -- date words ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "words, expected",
    [
        ("today", MON),
        ("tomorrow", date(2026, 12, 8)),
        ("tuesday", date(2026, 12, 8)),
        ("monday", MON),  # today counts
        ("this friday", date(2026, 12, 11)),
        ("in 2 weeks", date(2026, 12, 21)),
        ("in three days", date(2026, 12, 10)),
        ("the 14th", date(2026, 12, 14)),
        ("the 3rd", date(2027, 1, 3)),
        ("14 jan", date(2027, 1, 14)),
        ("January 14th", date(2027, 1, 14)),
        ("25 December", date(2026, 12, 25)),
        ("14/1", date(2027, 1, 14)),
        ("2027-02-01", date(2027, 2, 1)),
        ("yesterday", date(2026, 12, 6)),
        ("last friday", date(2026, 12, 4)),
    ],
)
def test_forward_date_words(words, expected):
    assert resolve_event_date(words, MON) == expected


def test_next_weekday_gives_both_readings():
    with pytest.raises(AmbiguousDate) as exc:
        resolve_event_date("next tuesday", MON)
    assert exc.value.choices == [date(2026, 12, 8), date(2026, 12, 15)]
    with pytest.raises(ValueError):
        resolve_event_date("next week", MON)


# -- add_event -----------------------------------------------------------------------------


def test_dentist_tuesday_3pm():
    result = _run(
        "add_event",
        _ctx("dentist tuesday 3pm"),
        title="Dentist",
        date="tuesday",
        start_time="15:00",
        kind="appointment",
    )
    assert result.ok, result.message
    e = Event.objects.get()
    assert _local(e.start) == "Tue 08 15:00" and e.minutes == 60
    assert e.calendar.is_default and e.source == "typed"


def test_length_copies_the_last_one_of_the_same_name():
    _run(
        "add_event",
        _ctx("dentist tue 3pm for 30 min"),
        title="Dentist",
        date="tuesday",
        start_time="15:00",
        minutes=30,
    )
    _run(
        "add_event",
        _ctx("dentist the 21st at 9"),
        title="dentist",
        date="the 21st",
        start_time="09:00",
    )
    assert Event.objects.order_by("start").last().minutes == 30


def test_no_time_asks_with_earlier_times_then_all_day():
    _run("add_event", _ctx("dentist tue 3pm"), title="Dentist", date="tuesday", start_time="15:00")
    ctx = _ctx("dentist friday")
    result = _run("add_event", ctx, title="Dentist", date="friday")
    assert not result.ok and "ask_user" in result.message and "15:00" in result.message
    result = _run("add_event", ctx, title="Dentist", date="friday", all_day=True)
    assert not result.ok  # brigit can't decide all-day for him
    ok = _run(
        "add_event", _answered(ctx, prompts.ALL_DAY), title="Dentist", date="friday", all_day=True
    )
    assert ok.ok, ok.message
    assert Event.objects.get(all_day=True).minutes == 24 * 60


def test_made_up_times_and_lengths_are_refused():
    ctx = _ctx("dentist tuesday at 3")
    assert not _run("add_event", ctx, title="Dentist", date="tuesday", start_time="10:00").ok
    result = _run("add_event", ctx, title="Dentist", date="tuesday", start_time="15:00", minutes=45)
    assert not result.ok and "Leave minutes out" in result.message
    assert _run(
        "add_event", _ctx("lunch tuesday noon"), title="Lunch", date="tuesday", start_time="12:00"
    ).ok


def test_next_tuesday_is_asked():
    ctx = _ctx("dentist next tuesday 3pm")
    result = _run("add_event", ctx, title="Dentist", date="next tuesday", start_time="15:00")
    assert not result.ok and "Tue 08 Dec" in result.message and "Tue 15 Dec" in result.message
    assert _run(
        "add_event",
        _answered(ctx, "Tue 15 Dec"),
        title="Dentist",
        date="2026-12-15",
        start_time="15:00",
    ).ok


def test_small_hours_on_a_relative_day_are_asked_once():
    ctx = _ctx("flight saturday 1am")
    result = _run("add_event", ctx, title="Flight", date="saturday", start_time="01:00")
    assert not result.ok and "either night" in result.message
    assert _run("add_event", ctx, title="Flight", date="12 dec", start_time="01:00").ok
    assert _local(Event.objects.get().start) == "Sat 12 01:00"


def test_a_weekday_time_already_gone_today_is_asked():
    ctx = _ctx("dentist monday 9am")
    result = _run("add_event", ctx, title="Dentist", date="monday", start_time="09:00")
    assert not result.ok and "has passed" in result.message


def test_clashes_are_added_and_named():
    _run(
        "add_event",
        _ctx("work 2 till 4 tuesday"),
        title="Work",
        date="tuesday",
        start_time="14:00",
        end_time="16:00",
        kind="work",
    )
    result = _run(
        "add_event",
        _ctx("dentist tuesday 3pm"),
        title="Dentist",
        date="tuesday",
        start_time="15:00",
    )
    assert result.ok and "Clashes with Work" in result.message
    assert Event.objects.count() == 2


def test_a_holiday_over_several_days_is_all_day():
    result = _run(
        "add_event",
        _ctx("away 14th to 18th"),
        title="Away",
        date="the 14th",
        end_date="the 18th",
        kind="travel",
    )
    assert result.ok, result.message
    e = Event.objects.get()
    assert e.all_day and e.first_day == date(2026, 12, 14) and e.last_day == date(2026, 12, 18)
    assert "all day" in services.describe(e)


# -- find, update, cancel, undo ------------------------------------------------------------


def test_move_cancel_and_undo_brings_it_back():
    add = _ctx("dentist tuesday 3pm")
    _run("add_event", add, title="Dentist", date="tuesday", start_time="15:00")
    e = Event.objects.get()
    found = _run("find_events", _ctx("what's on"), text="dentist")
    assert f"[id {e.pk}]" in found.data["events"][0]

    move = _ctx("move the dentist to thursday same time")
    assert _run("update_event", move, event_id=e.pk, date="thursday").ok
    e.refresh_from_db()
    assert _local(e.start) == "Thu 10 15:00" and e.minutes == 60

    cancel = _ctx("cancel the dentist")
    assert _run("cancel_event", cancel, event_id=e.pk).ok
    assert not services.between(MON, date(2026, 12, 20))
    records = CalendarTracker().entry_records(cancel.entry)
    assert records[0].label.startswith("Cancelled:")

    assert services.undo_entry(cancel.entry) == 1
    assert services.between(MON, date(2026, 12, 20)) == [e]
    assert services.undo_entry(add.entry) == 1
    assert not Event.objects.exists()


def test_find_events_by_day_for_an_ask_task():
    _run(
        "add_event",
        _ctx("dinner at sam's thursday 7pm"),
        title="Dinner at Sam's",
        date="thursday",
        start_time="19:00",
        kind="social",
    )
    result = _run("find_events", _ctx("what have I got thursday"), date="thursday", days=1)
    assert result.ok and "Dinner at Sam's" in result.data["events"][0]
    empty = _run("find_events", _ctx("anything friday?"), date="friday", days=1)
    assert empty.ok and "No events" in empty.message


def test_the_task_rules_use_forward_date_words():
    tracker = CalendarTracker()
    system = prompts.task_system(
        name=tracker.name,
        mode="change",
        guidance=tracker.guidance_for("change"),
        fallback=tracker.fallback_choice,
        fallback_rule=tracker.fallback_rule,
        dates=tracker.date_words,
    )
    assert "next <weekday>" in system and prompts.ALL_DAY in system


def test_the_agenda_page(logged_in):
    _run(
        "add_event",
        _ctx("dentist tuesday 3pm"),
        title="Dentist",
        date="tuesday",
        start_time="15:00",
        location="Smile Dental",
    )
    page = logged_in.get(reverse("calendar:agenda") + "?d=2026-12-07").content.decode()
    assert "Dentist" in page and "Smile Dental" in page and "15:00" in page

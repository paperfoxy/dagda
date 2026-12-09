"""Calendar (Phase 7, 0.7.1): typed events, Ben's 7 Dec answers."""

from datetime import date, datetime, timedelta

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
    page = logged_in.get(reverse("calendar:agenda") + "?week=2026-12-07").content.decode()
    assert "Dentist" in page and "Smile Dental" in page and "15:00" in page
    dentist = Event.objects.get(title="Dentist")
    assert reverse("calendar:event", args=[dentist.pk]) in page


# -- event page, edit and delete (0.7.5) ---------------------------------------------------


def _dentist():
    _run(
        "add_event",
        _ctx("dentist tuesday 3pm"),
        title="Dentist",
        date="tuesday",
        start_time="15:00",
        location="Smile Dental",
    )
    return Event.objects.get(title="Dentist")


def test_the_event_page_shows_it_with_edit_and_delete(logged_in):
    e = _dentist()
    page = logged_in.get(reverse("calendar:event", args=[e.pk])).content.decode()
    assert "Tuesday<b>8 December</b>" in page and "15:00<small>–</small>16:00" in page
    assert "1 hour" in page and "Smile Dental" in page
    assert "Typed into Dagda" in page
    assert reverse("calendar:event_edit", args=[e.pk]) in page
    assert reverse("calendar:event_delete", args=[e.pk]) in page


def test_editing_an_event_saves_it_and_marks_it_for_the_phone(logged_in):
    e = _dentist()
    Event.objects.filter(pk=e.pk).update(dirty=False)
    form = logged_in.get(reverse("calendar:event_edit", args=[e.pk])).content.decode()
    assert 'value="15:00"' in form and 'value="Smile Dental"' in form
    response = logged_in.post(
        reverse("calendar:event_edit", args=[e.pk]),
        {
            "title": "Dentist check-up",
            "kind": "appointment",
            "date": "2026-12-09",
            "start": "09:30",
            "end": "10:15",
            "location": "Smile Dental",
            "notes": "bring the form",
        },
    )
    assert response.status_code == 302
    e.refresh_from_db()
    assert e.title == "Dentist check-up" and e.dirty and e.notes == "bring the form"
    assert _local(e.start) == "Wed 09 09:30" and e.minutes == 45


def test_editing_to_all_day_over_several_days(logged_in):
    e = _dentist()
    logged_in.post(
        reverse("calendar:event_edit", args=[e.pk]),
        {
            "title": "Away",
            "kind": "travel",
            "date": "2026-12-08",
            "all_day": "on",
            "last_date": "2026-12-10",
        },
    )
    e.refresh_from_db()
    assert e.all_day and e.first_day == date(2026, 12, 8) and e.last_day == date(2026, 12, 10)


def test_an_edit_needs_times_or_all_day(logged_in):
    e = _dentist()
    page = logged_in.post(
        reverse("calendar:event_edit", args=[e.pk]),
        {"title": "Dentist", "kind": "other", "date": "2026-12-08"},
    ).content.decode()
    assert "Give a start and end time" in page


def test_deleting_an_event_cancels_it(logged_in):
    e = _dentist()
    response = logged_in.post(reverse("calendar:event_delete", args=[e.pk]))
    assert response.status_code == 302 and "week=2026-12-08" in response.url
    e.refresh_from_db()
    assert e.cancelled_at and e.dirty
    assert logged_in.get(reverse("calendar:event", args=[e.pk])).status_code == 404


# -- repeats (0.7.4) ----------------------------------------------------------------------


def test_brigit_makes_a_weekly_repeat_only_when_said():
    refused = _run(
        "add_event",
        _ctx("5-a-side thursday 7pm"),
        title="5-a-side",
        date="thursday",
        start_time="19:00",
        repeat="weekly",
    )
    assert not refused.ok and "repeat none" in refused.message
    ok = _run(
        "add_event",
        _ctx("5-a-side every thursday 7pm"),
        title="5-a-side",
        date="thursday",
        start_time="19:00",
        repeat="weekly",
    )
    assert ok.ok and "repeats weekly" in ok.message
    found = services.between(MON, date(2027, 1, 3))
    assert [e.first_day.day for e in found] == [10, 17, 24, 31]
    assert len({e.pk for e in found}) == 1


def test_monthly_on_the_weekday_and_until():
    ctx = _ctx("book club first monday of every month 8pm until march")
    ok = _run(
        "add_event",
        ctx,
        title="Book club",
        date="2027-01-04",
        start_time="20:00",
        repeat="monthly on the weekday",
        repeat_until="2027-03-31",
    )
    assert ok.ok, ok.message
    days = [e.first_day for e in services.between(date(2027, 1, 1), date(2027, 6, 30))]
    assert days == [date(2027, 1, 4), date(2027, 2, 1), date(2027, 3, 1)]


def test_a_series_moves_and_cancels_as_a_whole():
    _run(
        "add_event",
        _ctx("bins every other tuesday 7am"),
        title="Bins",
        date="tuesday",
        start_time="07:00",
        repeat="every 2 weeks",
    )
    e = Event.objects.get()
    moved = _run("update_event", _ctx("bins are at 8 now"), event_id=e.pk, start_time="08:00")
    assert moved.ok and "Every date in the series" in moved.message
    times = {_local(x.start)[-5:] for x in services.between(MON, date(2027, 1, 31))}
    assert times == {"08:00"}
    cancel = _ctx("cancel the bins")
    assert "whole series" in _run("cancel_event", cancel, event_id=e.pk).message
    assert not services.between(MON, date(2027, 1, 31))


def test_a_series_page_shows_the_date_tapped_and_edits_the_whole_series(logged_in):
    _run(
        "add_event",
        _ctx("book club first tuesday of every month 7pm"),
        title="Book club",
        date="tuesday",
        start_time="19:00",
        repeat="monthly on the weekday",
    )
    e = Event.objects.get()
    page = logged_in.get(reverse("calendar:event", args=[e.pk]) + "?on=2027-01-12").content
    page = page.decode()
    assert "Tuesday<b>12 January</b>" in page and "Monthly, since" in page
    assert "Edit series" in page and "on your phone" in page
    logged_in.post(
        reverse("calendar:event_edit", args=[e.pk]),
        {
            "title": "Book club",
            "kind": "social",
            "date": "2026-12-01",
            "start": "19:00",
            "end": "21:00",
        },
    )
    e.refresh_from_db()
    assert e.rrule.startswith("FREQ=MONTHLY;BYDAY=1TU")
    days = [x.first_day for x in services.between(MON, date(2027, 2, 28))]
    assert days == [date(2027, 1, 5), date(2027, 2, 2)]


def test_a_repeat_clashes_on_its_later_dates():
    _run(
        "add_event",
        _ctx("5-a-side every thursday 7pm"),
        title="5-a-side",
        date="thursday",
        start_time="19:00",
        repeat="weekly",
    )
    result = _run(
        "add_event",
        _ctx("dinner on the 17th at 7.30"),
        title="Dinner",
        date="the 17th",
        start_time="19:30",
    )
    assert result.ok and "Clashes with 5-a-side" in result.message


def test_phone_repeats_keep_their_skipped_and_moved_dates():
    from trackers.calendar import sync
    from trackers.calendar.models import Calendar

    text = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//phone//EN\r\n"
        "BEGIN:VEVENT\r\nUID:yoga\r\nDTSTART:20261208T180000Z\r\nDTEND:20261208T190000Z\r\n"
        "RRULE:FREQ=WEEKLY\r\nEXDATE:20261215T180000Z\r\nSUMMARY:Yoga\r\nEND:VEVENT\r\n"
        "BEGIN:VEVENT\r\nUID:yoga\r\nRECURRENCE-ID:20261222T180000Z\r\n"
        "DTSTART:20261223T180000Z\r\nDTEND:20261223T190000Z\r\nSUMMARY:Yoga\r\nEND:VEVENT\r\n"
        "END:VCALENDAR\r\n"
    )
    fields = sync.from_ical(text)
    fields.pop("uid")
    fields.pop("also")
    Event.objects.create(
        calendar=Calendar.default(), uid="yoga", ical=text, dirty=False, source="phone", **fields
    )
    days = [e.first_day.day for e in services.between(MON, date(2026, 12, 31))]
    assert days == [8, 23, 29]


# -- read-only calendars (0.7.4) -----------------------------------------------------------

FEED = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//work//EN\r\n"
    "BEGIN:VEVENT\r\nUID:w1\r\nDTSTART:20261208T090000Z\r\nDTEND:20261208T170000Z\r\n"
    "SUMMARY:Office day\r\nRRULE:FREQ=WEEKLY;COUNT=3\r\nEND:VEVENT\r\n"
    "BEGIN:VEVENT\r\nUID:w2\r\nDTSTART:20261210T140000Z\r\nDTEND:20261210T150000Z\r\n"
    "SUMMARY:Review\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_a_read_only_calendar_from_a_link(monkeypatch, logged_in):
    from trackers.calendar import feeds
    from trackers.calendar.models import Calendar

    monkeypatch.setattr(feeds, "fetch", lambda url: FEED)
    response = logged_in.post(
        reverse("calendar:feed_add"), {"name": "Work", "url": "https://example.org/w.ics"}
    )
    assert response.status_code == 302
    work = Calendar.objects.get(name="Work")
    assert not work.writable and work.events.count() == 2
    titles = [e.title for e in services.between(MON, date(2026, 12, 31))]
    assert titles.count("Office day") == 3 and "Review" in titles

    review = Event.objects.get(title="Review")
    refused = _run(
        "update_event", _ctx("move review to 4pm"), event_id=review.pk, start_time="16:00"
    )
    assert not refused.ok and "can't change" in refused.message
    clash = _run(
        "add_event",
        _ctx("dentist tuesday 3pm"),
        title="Dentist",
        date="tuesday",
        start_time="15:00",
    )
    assert "Clashes with Office day" in clash.message

    page = logged_in.get(reverse("settings")).content.decode()
    assert "Work" in page and "2 events" in page
    shown = logged_in.get(reverse("calendar:event", args=[review.pk])).content.decode()
    assert "read-only calendar" in shown
    assert reverse("calendar:event_edit", args=[review.pk]) not in shown
    assert logged_in.get(reverse("calendar:event_edit", args=[review.pk])).status_code == 404
    assert logged_in.post(reverse("calendar:event_delete", args=[review.pk])).status_code == 404

    logged_in.post(reverse("calendar:feed_toggle", args=[work.pk]))
    assert "Office day" not in [e.title for e in services.between(MON, date(2026, 12, 31))]
    logged_in.post(reverse("calendar:feed_delete", args=[work.pk]))
    assert not Calendar.objects.filter(name="Work").exists()


def test_a_link_that_fails_is_shown(monkeypatch):
    from trackers.calendar import feeds
    from trackers.calendar.models import Calendar

    def boom(url):
        raise OSError("no route to host")

    monkeypatch.setattr(feeds, "fetch", boom)
    cal = Calendar.objects.create(name="Gone", feed_url="https://x.invalid/a.ics", writable=False)
    assert feeds.refresh(cal) == 0
    cal.refresh_from_db()
    assert "no route" in cal.last_error


# -- holidays (Ben, 7 Dec) -----------------------------------------------------------------


def test_weekends_are_holidays_and_weekdays_can_be_marked(logged_in):
    from trackers.calendar.models import Holiday

    assert services.holidays(MON, date(2026, 12, 13)) == {date(2026, 12, 12), date(2026, 12, 13)}
    response = logged_in.post(reverse("calendar:holiday", args=["2026-12-11"]))
    assert response.status_code == 302 and "week=2026-12-11" in response.url
    assert date(2026, 12, 11) in services.holidays(MON, date(2026, 12, 13))
    page = logged_in.get(reverse("calendar:agenda") + "?week=2026-12-07").content.decode()
    assert page.count("is-holiday") >= 3  # Fri, Sat, Sun
    logged_in.post(reverse("calendar:holiday", args=["2026-12-11"]))
    assert not Holiday.objects.exists()
    logged_in.post(reverse("calendar:holiday", args=["2026-12-12"]))  # a weekend: nothing
    assert not Holiday.objects.exists()


def test_brigit_is_told_about_holidays():
    from trackers.calendar.models import Holiday

    Holiday.objects.create(day=date(2026, 12, 9))
    text = CalendarTracker().context(_ctx("what's on"))
    assert "Holidays off work: Wed 09 Dec" in text


def test_the_event_and_its_form_come_as_a_drawer(logged_in):
    e = _dentist()
    view = logged_in.get(reverse("calendar:event", args=[e.pk]) + "?drawer=1").content.decode()
    assert "<html" not in view and "Smile Dental" in view and "data-cal-open" in view
    form = logged_in.get(reverse("calendar:event_edit", args=[e.pk]) + "?drawer=1").content
    assert b"data-cal-form" in form and b"<html" not in form
    bad = logged_in.post(
        reverse("calendar:event_edit", args=[e.pk]) + "?drawer=1",
        {"title": "Dentist", "kind": "other", "date": "2026-12-08"},
    )
    assert b"Give a start and end time" in bad.content and b"<html" not in bad.content
    saved = logged_in.post(
        reverse("calendar:event_edit", args=[e.pk]) + "?drawer=1",
        {
            "title": "Dentist",
            "kind": "appointment",
            "date": "2026-12-10",
            "start": "09:00",
            "end": "09:30",
        },
    )
    assert saved.status_code == 302 and saved.url.endswith("?week=2026-12-10")
    page = logged_in.get(reverse("calendar:agenda") + f"?week=2026-12-07&event={e.pk}")
    assert f'data-open-url="/calendar/event/{e.pk}/"' in page.content.decode()


def test_the_week_rows_show_gym_planned_done_or_missed():
    from trackers.calendar.services import gym_state as _gym_state

    today = date(2026, 12, 9)
    assert _gym_state(True, True, date(2026, 12, 7), today) == "done"
    assert _gym_state(True, False, date(2026, 12, 7), today) == "missed"
    assert _gym_state(True, False, today, today) == "planned"
    assert _gym_state(False, True, date(2026, 12, 8), today) == "done"
    assert _gym_state(False, False, date(2026, 12, 8), today) == ""


def test_brigit_marks_days_off_and_undo_puts_them_back():
    from trackers.calendar.models import Holiday

    ctx = _ctx("booked friday to next tuesday off")
    result = _run("set_holiday", ctx, date="friday", last_date="2026-12-15")
    assert result.ok and "Fri 11 Dec, Mon 14 Dec, Tue 15 Dec" in result.message
    off = services.holidays(MON, date(2026, 12, 15))
    assert {date(2026, 12, 11), date(2026, 12, 14), date(2026, 12, 15)} <= off
    records = CalendarTracker().entry_records(ctx.entry)
    assert [r.label for r in records][0] == "Day off: Fri 11 Dec"
    again = _run("set_holiday", _ctx("friday off"), date="friday")
    assert again.ok and "already" in again.message

    back = _ctx("I'm working monday after all")
    unmark = _run("set_holiday", back, date="2026-12-14", off=False)
    assert unmark.ok and "Mon 14 Dec" in unmark.message
    assert date(2026, 12, 14) not in services.holidays(MON, date(2026, 12, 15))
    CalendarTracker().undo_entry(back.entry)
    assert date(2026, 12, 14) in services.holidays(MON, date(2026, 12, 15))
    CalendarTracker().undo_entry(ctx.entry)
    assert not Holiday.objects.live().exists()


def test_a_weekend_day_off_is_already_one():
    result = _run("set_holiday", _ctx("saturday off"), date="saturday")
    assert result.ok and "weekends always count" in result.message


def test_the_month_view_puts_events_on_as_stickers(logged_in):
    _dentist()
    page = logged_in.get(reverse("calendar:agenda") + "?month=2026-12").content.decode()
    assert "December 2026" in page and "cal-sticker k-none" in page and "Dentist" in page


def test_month_tape_and_straddling_stickers(user):
    """Ben, 8 Dec: one night over midnight straddles the line; 2+ all-day or 3+ timed days
    become tape from the first day to the last, broken at the bottom of a week."""
    from trackers.calendar.models import Calendar
    from trackers.calendar.page import _month

    tz = timezone.get_current_timezone()

    def add(title, start, hours, all_day=False):
        s = datetime(*start, tzinfo=tz)
        return Event.objects.create(
            calendar=Calendar.default(),
            user=user,
            title=title,
            start=s,
            end=s + timedelta(hours=hours),
            all_day=all_day,
        )

    add("Gig", (2026, 12, 11, 22), 4)  # Fri into Sat: same column
    add("Trip", (2026, 12, 19), 72, all_day=True)  # Sat to Mon: breaks at the week
    add("Conference", (2026, 12, 29, 9), 56)  # Tue to Thu, timed
    add("Late one", (2026, 12, 13, 23), 3)  # Sun into Mon: next column, stays as notes
    m = _month(date(2026, 12, 1), MON)
    assert [(s["e"].title, s["col"], s["row"]) for s in m["straddles"]] == [("Gig", 3, 5)]
    tapes = [
        (t["e"].title, t["col"], t["r0"], t["r1"], t["cut_top"], t["cut_bottom"])
        for t in m["tapes"]
    ]
    assert tapes == [
        ("Trip", 4, 6, 8, False, True),
        ("Trip", 5, 1, 2, True, False),
        ("Conference", 6, 2, 5, False, False),
    ]
    cells = {c["day"]: c for w in m["weeks"] for c in w}
    shown = lambda d: [s["e"].title for s in cells[d]["shown"]]  # noqa: E731
    assert shown(date(2026, 12, 12)) == [] and shown(date(2026, 12, 20)) == []
    assert shown(date(2026, 12, 13)) == ["Late one"] and shown(date(2026, 12, 14)) == ["Late one"]


def test_week_splits_timed_days_and_lays_all_day_across(user):
    """Ben, 8 Dec: a timed event over several days is a sticker a day filling its time; an
    all-day one is one long sticker across its days in the all-day row."""
    from trackers.calendar.models import Calendar
    from trackers.calendar.page import _grid

    tz = timezone.get_current_timezone()

    def add(title, start, hours, all_day=False):
        s = datetime(*start, tzinfo=tz)
        return Event.objects.create(
            calendar=Calendar.default(),
            user=user,
            title=title,
            start=s,
            end=s + timedelta(hours=hours),
            all_day=all_day,
        )

    add("Office days", (2026, 12, 8, 9), 56)  # Tue 09:00 to Thu 17:00
    add("Leave", (2026, 12, 9), 48, all_day=True)  # Wed and Thu
    add("Trip", (2026, 12, 12), 72, all_day=True)  # Sat to Mon: runs past the week
    g = _grid(MON, list(services.between(MON, MON + timedelta(days=6))), {}, MON, NOW, False, set())
    pieces = [
        (c["day"].day, b["time"], b["from_before"], b["goes_on"])
        for c in g["cols"]
        for b in c["blocks"]
    ]
    assert pieces == [
        (8, "09:00 →", False, True),
        (9, "Tue 09:00 → Thu 17:00", True, True),
        (10, "→ 17:00", True, False),
    ]
    mid = g["cols"][2]["blocks"][0]
    assert mid["top"] == 0 and mid["height"] == 100
    row = [(a["e"].title, a["c0"], a["c1"], a["cut_r"]) for a in g["allday"]]
    assert row == [("Leave", 4, 6, False), ("Trip", 7, 9, True)]


def test_week_overlaps_sit_side_by_side_or_stepped_in(user):
    """8 Dec: stickers that start within half an hour of each other sit side by side; one
    that starts later inside another steps in (and casts a shadow edge), so none is hidden."""
    from trackers.calendar.models import Calendar
    from trackers.calendar.page import _grid

    tz = timezone.get_current_timezone()

    def add(title, h, m, mins):
        s = datetime(2026, 12, 10, h, m, tzinfo=tz)
        Event.objects.create(
            calendar=Calendar.default(),
            user=user,
            title=title,
            start=s,
            end=s + timedelta(minutes=mins),
        )

    add("Work", 9, 0, 510)
    add("Dentist", 10, 0, 30)
    add("Follow up", 10, 15, 45)
    add("Gym", 18, 0, 60)
    g = _grid(MON, list(services.between(MON, MON + timedelta(days=6))), {}, MON, NOW, False, set())
    lay = {b["e"].title: (b["lane"], b["lanes"], b["indent"]) for b in g["cols"][3]["blocks"]}
    assert lay == {
        "Work": (0, 1, 0),
        "Dentist": (0, 2, 1),
        "Follow up": (1, 2, 1),
        "Gym": (0, 1, 0),
    }


def test_week_sharpie_sits_on_the_edge_it_points_past(logged_in, user):
    """Ben, 8 Dec: the /\\ or \\/ with its time goes at the top or bottom of the sticker."""
    from trackers.calendar.models import Calendar

    tz = timezone.get_current_timezone()
    for title, h, mins in [("Early flight", 5, 150), ("Late hike", 21, 150)]:
        s = datetime(2026, 12, 10, h, 30, tzinfo=tz)
        Event.objects.create(
            calendar=Calendar.default(),
            user=user,
            title=title,
            start=s,
            end=s + timedelta(minutes=mins),
        )
    page = logged_in.get(reverse("calendar:agenda") + "?week=2026-12-07").content.decode()
    early = page.split("Early flight")[0].rsplit("cal-block", 1)[1]
    assert 'cal-offrow"><span class="sr-only">05:30</span><span class="cal-offmark"' in early
    late = page.split("Late hike")[1].split("</a>")[0]
    mark = '<span class="cal-offmark" title="Runs past 23:00"><b>0000</b>'
    assert '<span class="cal-offrow is-down">' + mark in late


def test_dashboard_card_shows_the_next_ones_as_stickers(logged_in, user):
    """Ben picked C (8 Dec): the next three events (gym left to the lamps) as sticky notes."""
    from trackers.calendar.categories import get_or_make
    from trackers.calendar.models import Calendar

    now = timezone.localtime()
    for i, (title, kind) in enumerate(
        [
            ("Dentist", "appointment"),
            ("Leg day", "gym"),
            ("Pub", "social"),
            ("Train", "travel"),
            ("Fourth", "work"),
            ("Fifth", "other"),
        ]
        + [(f"Event {n}", "work") for n in range(6, 13)]
    ):
        s = now + timedelta(days=i + 1)
        Event.objects.create(
            calendar=Calendar.default(),
            user=user,
            title=title,
            start=s,
            end=s + timedelta(hours=1),
            category=get_or_make(kind)[0],
        )
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert "widget-calendar" in page and "cld-note k-c" in page
    assert "Pub" in page and "Event 10" in page and "Event 11" not in page  # ten rows sent
    assert "Leg day" not in page and "is-clash" not in page  # gym days are the lamps


def test_dashboard_card_lays_clashes_side_by_side(logged_in, user):
    """Ben, 8 Dec: events at the same time share a row, side by side, and don't count
    towards the three."""
    from trackers.calendar.models import Calendar

    s = timezone.localtime() + timedelta(days=1)
    plan = [("Dentist", 0.02), ("Call mum", 1)] + [(f"E{n}", 1) for n in range(10)]
    for title, step in plan:
        Event.objects.create(
            calendar=Calendar.default(), user=user, title=title, start=s, end=s + timedelta(hours=1)
        )
        s += timedelta(days=step)
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert page.count('class="cld-row') == 10 and page.count("cld-row is-clash") == 1
    assert "Call mum" in page and ">E8<" in page and ">E9<" not in page  # a token can hold E9


def test_saving_or_deleting_in_the_drawer_goes_back_to_the_view_it_was_opened_over(logged_in):
    # Ben, 9 Dec: edit on the month and land back on the same month, not the event's week
    e = _dentist()
    agenda = reverse("calendar:agenda")
    month = f"http://testserver{agenda}?month=2027-01&did=1&event={e.pk}"
    data = {
        "title": "Dentist",
        "kind": "appointment",
        "date": "2026-12-10",
        "start": "09:00",
        "end": "09:30",
    }
    saved = logged_in.post(
        reverse("calendar:event_edit", args=[e.pk]) + "?drawer=1", data, HTTP_REFERER=month
    )
    assert saved.status_code == 302 and saved.url == f"{agenda}?month=2027-01&did=1"
    # a page somewhere else, or another site, doesn't count: the event's week
    other = logged_in.post(
        reverse("calendar:event_edit", args=[e.pk]) + "?drawer=1",
        data,
        HTTP_REFERER="https://evil.example/calendar/?month=2027-01",
    )
    assert other.url.endswith("?week=2026-12-10")
    gone = logged_in.post(reverse("calendar:event_delete", args=[e.pk]), HTTP_REFERER=month)
    assert gone.url == f"{agenda}?month=2027-01&did=1"

"""Review 5 fixes (8 Dec): calendar time and length guards, clashes, categories brigit
already knows, renames reaching the phone, multi-day edits, date words."""

from datetime import date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.dates import resolve_date, resolve_event_date
from journal.models import Note
from trackers.calendar import categories
from trackers.calendar.models import Calendar, Event
from trackers.calendar.tracker import CalendarTracker

from .test_calendar import _ctx, _run

pytestmark = pytest.mark.django_db
MON = date(2026, 12, 7)


def _add(text, **kw):
    kw.setdefault("category", "Uncategorised")
    return _run("add_event", _ctx(text), **kw)


# -- B1, B2: times ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, words, clock",
    [
        ("dentist on the 9th", "the 9th", "09:00"),
        ("dentist 14 jan", "14 jan", "14:00"),
        ("dentist jan 14", "jan 14", "14:00"),
        ("dentist 12/1", "12/1", "12:00"),
        ("dentist in 3 days", "in 3 days", "15:00"),
        ("dentist tuesday 3pm", "tuesday", "15:45"),
    ],
)
def test_a_time_the_person_never_gave_is_refused(text, words, clock):
    r = _add(text, title="Dentist", date=words, start_time=clock)
    assert not r.ok and "never gave" in r.message
    assert not Event.objects.exists()


@pytest.mark.parametrize(
    "text, clock",
    [
        ("dentist tuesday 3pm", "15:00"),
        ("dentist tuesday 3:45pm", "15:45"),
        ("dentist tuesday 15.30", "15:30"),
        ("dentist tuesday half 3", "15:30"),
        ("dentist tuesday quarter to 4", "15:45"),
        ("dinner tuesday at 7", "19:00"),
        ("dinner tuesday 1930", "19:30"),
        ("lunch tuesday noon", "12:00"),
        ("dentist on the 9th at 9", "09:00"),
    ],
)
def test_times_the_person_gave_are_taken(text, clock):
    assert _add(text, title="Thing", date="tuesday", start_time=clock).ok


# -- B3: lengths ---------------------------------------------------------------------------


def test_half_an_hour_is_not_an_hour():
    said = "call mum tuesday 3pm for half an hour"
    r = _add(said, title="Call mum", date="tuesday", start_time="15:00", minutes=60)
    assert not r.ok
    assert _add(said, title="Call mum", date="tuesday", start_time="15:00", minutes=30).ok


def test_an_hour_and_an_hour_and_a_half():
    assert _add("gym tuesday 6pm for an hour", title="Gym", date="tuesday", start_time="18:00",
                minutes=60).ok  # fmt: skip
    assert _add("film tuesday 8pm, an hour and a half", title="Film", date="tuesday",
                start_time="20:00", minutes=90).ok  # fmt: skip


# -- B4: all-day events don't clash ----------------------------------------------------------


def test_an_all_day_event_lists_no_clashes():
    _add("dentist wed 10am", title="Dentist", date="wednesday", start_time="10:00")
    r = _add("holiday wed to fri all day", title="Holiday", date="wednesday",
             end_date="friday", all_day=True)  # fmt: skip
    assert r.ok and "Clashes" not in r.message
    r = _add("coffee wed 10am", title="Coffee", date="wednesday", start_time="10:00")
    assert "Clashes with Dentist" in r.message and "Holiday" not in r.message


# -- B5, P3: categories the person already chose ---------------------------------------------


def test_a_title_filed_before_needs_no_question():
    health, _ = categories.get_or_make("Health")
    start = timezone.now() - timedelta(days=30)
    Event.objects.create(calendar=Calendar.default(), title="Dentist", start=start,
                         end=start + timedelta(hours=1), category=health)  # fmt: skip
    r = _run("add_event", _ctx("dentist tuesday 3pm"), title="Dentist", date="tuesday",
             start_time="15:00", category="Health")  # fmt: skip
    assert r.ok and "Which category" not in r.message
    assert Event.objects.get(title="Dentist", source_entry__isnull=False).category == health


def test_a_learned_note_settles_the_category():
    categories.get_or_make("Health")
    note = Note.objects.create(phrase="dentist", meaning="category Health", tracker="calendar")
    ctx = _ctx("physio tuesday 3pm, it's like the dentist")
    ctx.entry.notes_used.add(note)
    r = _run("add_event", ctx, title="Physio", date="tuesday", start_time="15:00",
             category="Health")  # fmt: skip
    assert r.ok and "Which category" not in r.message
    assert Event.objects.get().category.name == "Health"


def test_the_question_offers_brigits_own_pick_first():
    for name in ("Work", "Friends", "Gym"):
        cat, _ = categories.get_or_make(name)
        for _ in range(3):
            s = timezone.now()
            Event.objects.create(calendar=Calendar.default(), title=name, start=s,
                                 end=s + timedelta(hours=1), category=cat)  # fmt: skip
    categories.get_or_make("Health")
    r = _run("add_event", _ctx("dentist tuesday 3pm"), title="Dentist", date="tuesday",
             start_time="15:00", category="Health")  # fmt: skip
    assert "with choices Health, " in r.message


# -- B6: renames reach the phone ---------------------------------------------------------------


def test_renaming_a_category_sends_its_events_again(logged_in):
    work, _ = categories.get_or_make("Work")
    start = timezone.now()
    e = Event.objects.create(
        calendar=Calendar.default(),
        title="Standup",
        start=start,
        end=start + timedelta(hours=1),
        category=work,
        dirty=False,
    )
    logged_in.post(reverse("calendar:categories"),
                   {f"name-{work.pk}": "Job", f"hue-{work.pk}": work.hue})  # fmt: skip
    e.refresh_from_db()
    assert e.dirty and e.category.name == "Job"


# -- B7: multi-day timed events keep their length in the edit form -----------------------------


def test_editing_a_timed_event_over_two_nights_keeps_its_end(logged_in):
    tz = timezone.get_current_timezone()
    e = Event.objects.create(
        calendar=Calendar.default(),
        title="Festival",
        start=datetime(2026, 12, 11, 22, 0, tzinfo=tz),
        end=datetime(2026, 12, 13, 2, 0, tzinfo=tz),
    )
    r = logged_in.post(reverse("calendar:event_edit", args=[e.pk]), {
        "title": "Festival!", "date": "2026-12-11", "start": "22:00", "end": "02:00"})  # fmt: skip
    assert r.status_code == 302
    e.refresh_from_db()
    assert e.title == "Festival!"
    assert timezone.localtime(e.end) == datetime(2026, 12, 13, 2, 0, tzinfo=tz)


# -- P2: date words ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "words, expected",
    [
        ("sat", date(2026, 12, 12)),
        ("thurs", date(2026, 12, 10)),
        ("weds", date(2026, 12, 9)),
        ("next weds", None),
        ("wenesday", date(2026, 12, 9)),
        ("friday week", date(2026, 12, 18)),
        ("a week on friday", date(2026, 12, 18)),
        ("monday week", date(2026, 12, 14)),
        ("january 14", date(2027, 1, 14)),
        ("tomorrow", date(2026, 12, 8)),
    ],
)
def test_short_and_british_date_words(words, expected):
    if expected is None:
        with pytest.raises(ValueError):
            resolve_event_date(words, MON)
    else:
        assert resolve_event_date(words, MON) == expected


def test_short_weekdays_look_back_for_logging():
    assert resolve_date("fri", MON) == date(2026, 12, 4)


def test_calendar_splits_plans_for_later_only_to_itself():
    assert "only a calendar task" in CalendarTracker.analyse_hint

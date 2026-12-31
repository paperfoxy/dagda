"""Calendar categories (Ben, 8 Dec): all custom, own colours, gym toggle, several per event,
and pulled events sorted by brigit."""

import random
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from journal.models import Entry, Job
from trackers.calendar import categories, feeds, sorting
from trackers.calendar.categories import _gap, get_or_make, pick_hue
from trackers.calendar.models import Calendar, Category, Event
from trackers.calendar.tracker import LEAVE, CalendarTracker

from .test_calendar import _answered, _ctx, _run

pytestmark = pytest.mark.django_db


def _event(title, cat=None, days=1, **kw):
    start = timezone.now() + timedelta(days=days)
    return Event.objects.create(
        calendar=Calendar.default(),
        title=title,
        start=start,
        end=start + timedelta(hours=1),
        category=cat,
        **kw,
    )


def test_new_colours_keep_away_from_the_others():
    rng = random.Random(1)
    taken = []
    for _ in range(6):
        taken.append(pick_hue(taken, rng))
    gaps = [min(_gap(a, b) for b in taken if b is not a) for a in taken]
    assert min(gaps) >= 40  # six spread round the wheel, not bunched


def test_get_or_make_ignores_case_and_gym_starts_as_gym():
    gym, made = get_or_make("gym")
    assert made and gym.name == "Gym" and gym.is_gym
    again, made = get_or_make("GYM")
    assert not made and again == gym
    work, _ = get_or_make("work")
    assert not work.is_gym and work.hue != gym.hue


def test_brigit_asks_until_a_category_is_settled():
    ctx = _ctx("dentist tuesday 3pm")
    first = _run(
        "add_event", ctx, title="Dentist", date="tuesday", start_time="15:00", category="Health"
    )
    assert first.ok and "Which category is Dentist?" in first.message
    e = Event.objects.get()
    assert e.category is None and not Category.objects.exists()  # never made up

    answered = _answered(ctx, "Health")
    done = _run("set_event_category", answered, event_id=e.pk, category="Health")
    assert done.ok
    e.refresh_from_db()
    assert e.category.name == "Health" and e.category.hue is not None

    for i in range(2):
        _event(f"Physio {i}", e.category)
    settled = _run(
        "add_event",
        _ctx("gp friday 10am"),
        title="GP",
        date="friday",
        start_time="10:00",
        category="health",
    )
    assert settled.ok and "Which category" not in settled.message
    assert Event.objects.get(title="GP").category.name == "Health"


def test_an_event_can_be_in_several_categories():
    ctx = _answered(_ctx("gig with work friday 8pm"), "Work, Gigs")
    result = _run(
        "add_event", ctx, title="Work gig", date="friday", start_time="20:00", category="Work, Gigs"
    )
    assert result.ok, result.message
    e = Event.objects.get()
    assert [c.name for c in e.cats] == ["Work", "Gigs"]
    assert e.category_name == "Work · Gigs"
    assert "is-multi" in e.kclass and f"k2-c{e.cats[1].pk}" in e.kclass
    gym = get_or_make("Gym")[0]
    e.also.add(gym)
    assert Event.objects.get().is_gym  # any of them counting as gym is enough


def test_leave_uncategorised_is_the_last_button_for_calendar_tasks():
    entry = Entry.objects.create(text="x", source=Entry.Source.CALENDAR)
    job = Job.objects.create(entry=entry, kind=Job.Kind.TASK, tracker="calendar")
    assert CalendarTracker().fallback_for(job)[0] == LEAVE
    typed = Job.objects.create(
        entry=Entry.objects.create(text="y"), kind=Job.Kind.TASK, tracker="calendar"
    )
    assert CalendarTracker().fallback_for(typed, "Which category is GP?")[0] == LEAVE
    assert CalendarTracker().fallback_for(typed, "What time?")[0] != LEAVE
    e = _event("Thing")
    done = _run("set_event_category", _answered(_ctx("x"), LEAVE), event_id=e.pk, category=LEAVE)
    assert done.ok
    e.refresh_from_db()
    assert e.category is None and e.category_left
    assert sorting.queue(timezone.now()) == 0  # left on purpose: never asked again


def test_uncategorised_events_queue_for_brigit_a_few_at_a_time():
    now = timezone.now()
    for i in range(12):
        _event(f"Later {i}", days=i + 1)
    _event("Long ago", days=-400)
    _event("Sorted", get_or_make("Work")[0])
    assert sorting.queue(now) == sorting.PER_TICK
    jobs = Job.objects.filter(tracker="calendar")
    assert jobs.count() == 10 and all(j.entry.source == "calendar" for j in jobs)
    assert "set_event_category" in jobs.first().instruction
    assert sorting.queue(now) == 3  # the rest, the old one included (no date limit)
    assert sorting.queue(now) == 0


FEED = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//work//EN\r\n"
    "BEGIN:VEVENT\r\nUID:w2\r\nDTSTART:20261210T140000Z\r\nDTEND:20261210T150000Z\r\n"
    "SUMMARY:Review\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_a_feed_refresh_keeps_the_event_and_its_category(monkeypatch):
    monkeypatch.setattr(feeds, "fetch", lambda url: FEED)
    cal = Calendar.objects.create(name="Work", feed_url="https://x/a.ics", writable=False)
    feeds.refresh(cal)
    review = Event.objects.get(title="Review")
    assert review.category is None
    assert sorting.queue(timezone.now()) == 1
    ok = _run(
        "set_event_category", _answered(_ctx("x"), "Work"), event_id=review.pk, category="Work"
    )
    assert ok.ok  # allowed on a read-only calendar: it stays in Dagda
    feeds.refresh(cal)
    again = Event.objects.get(title="Review")
    assert again.pk == review.pk and again.category.name == "Work"
    assert sorting.queue(timezone.now()) == 0


def test_a_failed_task_is_tried_again_a_few_times():
    """Ben, 8 Dec 10:15: anything uncategorised is swept up, and a task that failed is
    sent again (three tries); one whose question is waiting or was dismissed isn't."""
    now = timezone.now()
    e = _event("Thing")
    for _ in range(sorting.TRIES):
        assert sorting.queue(now) == 1
        assert sorting.queue(now) == 0  # its task is still waiting
        e.refresh_from_db()
        Job.objects.filter(pk=e.category_job_id).update(status=Job.Status.FAILED)
    assert sorting.queue(now) == 0  # three failures: stops
    e.refresh_from_db()
    assert e.category_tries == sorting.TRIES

    asked = _event("Asked")
    sorting.queue(now)
    asked.refresh_from_db()
    job = asked.category_job
    q = job.clarifications.create(question="Which category is Asked?", tool_call_id="t1")
    job.status = Job.Status.NEEDS_INPUT
    job.save()
    assert sorting.queue(now) == 0
    from journal.queue import dismiss

    dismiss(q)
    assert sorting.queue(now) == 0  # dismissed: taken as leave it


def test_brigits_own_question_holds_off_the_sweep():
    import dataclasses

    ctx = _ctx("dentist tuesday 3pm")
    job = Job.objects.create(
        entry=ctx.entry, kind=Job.Kind.TASK, tracker="calendar", status=Job.Status.RUNNING
    )
    ctx = dataclasses.replace(ctx, job=job)
    _run("add_event", ctx, title="Dentist", date="tuesday", start_time="15:00", category="Health")
    e = Event.objects.get()
    assert e.category is None and e.category_job == job
    assert sorting.queue(timezone.now()) == 0


def test_unticking_every_key_leaves_it_uncategorised(logged_in):
    e = _event("Thing", get_or_make("Work")[0])
    e.refresh_from_db()
    form = {
        "title": "Thing",
        "date": timezone.localtime(e.start).date().isoformat(),
        "start": timezone.localtime(e.start).strftime("%H:%M"),
        "end": timezone.localtime(e.end).strftime("%H:%M"),
    }
    logged_in.post(reverse("calendar:event_edit", args=[e.pk]), form)
    e.refresh_from_db()
    assert e.category is None and e.category_left
    never = _event("Never sorted")
    logged_in.post(reverse("calendar:event_edit", args=[never.pk]), {**form, "title": "Never"})
    never.refresh_from_db()
    assert not never.category_left  # saved without picking: brigit still sorts it


def test_the_category_colours_page(logged_in):
    work = get_or_make("Work")[0]
    page = logged_in.get(reverse("calendar:categories")).content.decode()
    assert "Category colours" in page and f'name="hue-{work.pk}"' in page
    assert (
        reverse("calendar:categories")
        in logged_in.get(reverse("settings_section", args=["calendar"])).content.decode()
    )
    logged_in.post(
        reverse("calendar:categories"),
        {f"name-{work.pk}": "Job", f"hue-{work.pk}": "200", f"gym-{work.pk}": "on"},
    )
    work.refresh_from_db()
    assert (work.name, work.hue, work.is_gym) == ("Job", 200, True)


def test_the_edit_form_ticks_several(logged_in):
    e = _event("Gig", get_or_make("Gigs")[0])
    page = logged_in.get(reverse("calendar:event_edit", args=[e.pk])).content.decode()
    assert 'type="checkbox" name="category" value="Gigs" checked' in page
    start = timezone.localtime(e.start)
    logged_in.post(
        reverse("calendar:event_edit", args=[e.pk]),
        {
            "title": "Gig",
            "category": ["Gigs"],
            "new_category": "Friends, Work",
            "date": start.date().isoformat(),
            "start": start.strftime("%H:%M"),
            "end": (start + timedelta(hours=1)).strftime("%H:%M"),
            "location": "",
            "notes": "",
        },
    )
    e.refresh_from_db()
    assert [c.name for c in e.cats] == ["Gigs", "Friends", "Work"]
    assert categories.top(1)[0].uses == 1


def test_the_plus_key_makes_categories_before_save(logged_in):
    get_or_make("Gigs")
    html = logged_in.post(reverse("calendar:category_add"), {"name": "running, gigs"}).content
    html = html.decode()
    assert 'value="Running" checked' in html and 'value="Gigs" checked' in html
    assert "--kc: hsl(" in html  # its own colour, before the page knows it
    assert Category.objects.filter(name="Running").exists()
    assert Category.objects.count() == 2

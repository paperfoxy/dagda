"""Phase 7 extras: planned gym days ticked off by workouts, busy(day), and the no-workout
alert knowing about planned gym days."""

from datetime import date, datetime, time, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from trackers.calendar import services
from trackers.calendar.categories import get_or_make
from trackers.calendar.models import Calendar, Event
from trackers.exercise.models import Workout

pytestmark = pytest.mark.django_db

MON = date(2026, 12, 7)


def _at(day, h, m=0):
    return timezone.make_aware(datetime.combine(day, time(h, m)))


def _event(title, day, h=18, minutes=60, cat=None, **kw):
    start = _at(day, h) if not kw.get("all_day") else _at(day, 0)
    e = Event.objects.create(
        calendar=Calendar.default(),
        title=title,
        start=start,
        end=start + timedelta(minutes=minutes),
        category=cat,
        **kw,
    )
    return e


def test_a_workout_that_day_ticks_off_the_planned_gym():
    gym, _ = get_or_make("Gym")
    _event("Gym", MON, cat=gym)
    _event("Gym", MON + timedelta(days=2), cat=gym)
    _event("Gym", MON + timedelta(days=4), cat=gym)
    _event("Dentist", MON + timedelta(days=1))
    Workout.objects.create(name="Push", started_at=_at(MON, 18, 5))
    Workout.objects.create(name="Pull", started_at=_at(MON + timedelta(days=3), 7))
    days = services.gym_days(MON, MON + timedelta(days=6), today=MON + timedelta(days=4))
    states = [days[MON + timedelta(days=i)].state for i in range(7)]
    # Mon done, Wed missed, Thu done unplanned, Fri still to come
    assert states == ["done", "", "missed", "done", "planned", "", ""]
    assert [w.name for w in days[MON].workouts] == ["Push"]


def test_a_weekly_gym_series_ticks_date_by_date():
    gym, _ = get_or_make("Gym")
    _event("Gym", MON, cat=gym, rrule="FREQ=WEEKLY")
    Workout.objects.create(started_at=_at(MON + timedelta(days=7), 18))
    days = services.gym_days(MON, MON + timedelta(days=14), today=MON + timedelta(days=15))
    assert days[MON].state == "missed"
    assert days[MON + timedelta(days=7)].state == "done"
    assert days[MON + timedelta(days=14)].state == "missed"


def test_the_drawer_shows_the_workout_that_ticked_it_off(logged_in):
    gym, _ = get_or_make("Gym")
    e = _event("Gym", MON, cat=gym)
    w = Workout.objects.create(name="Legs", started_at=_at(MON, 18, 10))
    page = logged_in.get(reverse("calendar:event", args=[e.pk]) + "?drawer=1").content.decode()
    assert "cal-evgym is-done" in page and "Legs at 18:10" in page
    assert w.get_absolute_url() in page
    w.delete()
    page = logged_in.get(reverse("calendar:event", args=[e.pk]) + "?drawer=1").content.decode()
    assert "cal-evgym is-missed" in page and "Missed" in page
    other = _event("Dentist", MON)
    page = logged_in.get(reverse("calendar:event", args=[other.pk]) + "?drawer=1")
    assert "cal-evgym" not in page.content.decode()


def test_busy_merges_overlaps_and_reads_the_evening():
    _event("Work", MON, h=9, minutes=8 * 60)
    _event("Call", MON, h=16, minutes=60)  # 16-17, half inside work
    _event("Dinner with Sam", MON, h=19, minutes=120)  # 19-21
    _event("Bank holiday", MON, all_day=True, minutes=24 * 60)
    _event("Flight", MON - timedelta(days=1), h=23, minutes=120)  # into Mon 01:00
    b = services.busy(MON)
    # 00-01 + 09-17 + 19-21 = 11 h: the call is inside work, so counted once
    assert b.busy_minutes == 11 * 60 and b.busy_hours == 11.0
    assert timezone.localtime(b.first_start).hour == 9  # the flight started on Sunday
    assert timezone.localtime(b.last_end).hour == 21
    assert b.evening_busy
    assert b.free_evening_minutes == 3 * 60  # 17-19 and 21-22
    assert [e.title for e in b.eating_out] == ["Dinner with Sam"]
    assert len(b.events) == 5 and len(b.timed) == 4


def test_busy_on_a_free_day():
    b = services.busy(MON)
    assert b.busy_minutes == 0 and b.first_start is None and not b.evening_busy
    assert b.free_evening_minutes == 5 * 60 and b.eating_out == [] and b.gym.state == ""


def test_a_meal_category_counts_as_eating_out():
    food, _ = get_or_make("Eating out")
    _event("Sam's birthday", MON, cat=food)
    _event("Teams meeting", MON, h=10)  # "tea" only as a whole word
    assert [e.title for e in services.busy(MON).eating_out] == ["Sam's birthday"]


# -- the no-workout alert ----------------------------------------------------------------


@pytest.fixture
def no_workout():
    from trackers.exercise.alerts import _no_workout

    return lambda now: _no_workout(now, {"days": 4, "hour": 17})


def test_the_nudge_names_planned_gym_days_that_were_missed(no_workout):
    gym, _ = get_or_make("Gym")
    today = MON + timedelta(days=7)
    Workout.objects.create(started_at=_at(MON, 18))
    _event("Gym", MON + timedelta(days=2), cat=gym)  # Wed, missed
    _event("Gym", MON + timedelta(days=4), cat=gym)  # Fri, missed
    (alert,) = no_workout(_at(today, 18))
    assert alert.text.startswith("No workout for 7 days. The last one was Mon 7 Dec.")
    assert alert.text.endswith("Planned gym missed on Wed 9 and Fri 11.")


def test_the_nudge_waits_while_gym_is_still_planned_today(no_workout):
    gym, _ = get_or_make("Gym")
    today = MON + timedelta(days=7)
    Workout.objects.create(started_at=_at(MON, 18))
    _event("Gym", today, h=19, cat=gym)
    assert no_workout(_at(today, 18)) == []
    (alert,) = no_workout(_at(today, 21))  # the gym time has passed with nothing logged
    assert "Planned gym missed" not in alert.text  # today isn't over yet


def test_the_nudge_ignores_the_calendar_when_it_is_off(no_workout, settings):
    settings.DAGDA_TRACKERS = ["exercise"]
    gym, _ = get_or_make("Gym")
    today = MON + timedelta(days=7)
    Workout.objects.create(started_at=_at(MON, 18))
    _event("Gym", MON + timedelta(days=2), cat=gym)
    _event("Gym", today, h=19, cat=gym)
    (alert,) = no_workout(_at(today, 18))
    assert alert.text == "No workout for 7 days. The last one was Mon 7 Dec."

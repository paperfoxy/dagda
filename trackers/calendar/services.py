"""Plain functions for reading and writing events."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone

from trackers.calendar.models import Event

DEFAULT_MINUTES = 60  # an event with no length and none to copy (Ben, 7 Dec)


def midnight(day: date) -> datetime:
    return datetime.combine(day, time(0, 0), timezone.get_current_timezone())


def when(e: Event) -> str:
    """ "Tue 08 Dec 15:00-15:30", "Fri 11 Dec, all day", "Sat 12 Dec 22:00 to Sun 01:00" """
    start, end = timezone.localtime(e.start), timezone.localtime(e.end)
    if e.all_day:
        if e.last_day > e.first_day:
            return f"{e.first_day:%a %d %b} to {e.last_day:%a %d %b}, all day"
        return f"{e.first_day:%a %d %b}, all day"
    if end.date() == start.date() or e.last_day == start.date():
        return f"{start:%a %d %b %H:%M}-{end:%H:%M}"
    return f"{start:%a %d %b %H:%M} to {end:%a %d %b %H:%M}"


def describe(e: Event) -> str:
    """ "Tue 08 Dec 15:00-15:30 Dentist (Health) at Smile Dental" """
    text = f"{when(e)} {e.title}"
    if e.category_id:
        text += f" ({e.category_name.replace(' · ', ', ')})"
    if e.location:
        text += f" at {e.location}"
    if e.rrule:
        from trackers.calendar.repeats import describe_rule

        text += f", {describe_rule(e.rrule)}"
    if not e.calendar.writable:
        text += f" [{e.calendar.name}, read-only]"
    if e.cancelled_at:
        text += " [cancelled]"
    return text


def between(first: date, last: date) -> list[Event]:
    """Live events that touch any day from first to last, a repeating event once for
    each of its dates there (copies of its row, same id)."""
    from trackers.calendar import repeats

    start, end = midnight(first), midnight(last + timedelta(days=1))
    plain = Event.objects.live().filter(rrule="", start__lt=end, end__gt=start)
    return repeats.expand(start, end, plain.with_cats())


def search(text: str, around: date, days: int = 365) -> list[Event]:
    """Live events whose title, place or notes hold the text, within a year either side."""
    start, end = midnight(around - timedelta(days=days)), midnight(around + timedelta(days=days))
    found = Event.objects.live().filter(Q(start__lt=end, end__gt=start) | ~Q(rrule=""))
    for word in text.split():
        found = found.filter(
            Q(title__icontains=word) | Q(location__icontains=word) | Q(notes__icontains=word)
        )
    return list(found.order_by("start")[:40])


def _same_title(title: str):
    return Event.objects.filter(title__iexact=title.strip(), all_day=False).order_by("-start")


def usual_minutes(title: str) -> int:
    """How long to make an event with no length: the last one of the same name, else an
    hour (Ben, 7 Dec: a wrong length is harmless and easy to change)."""
    last = _same_title(title).first()
    return last.minutes if last and last.minutes else DEFAULT_MINUTES


def past_times(title: str, limit: int = 3) -> list[str]:
    """Start times of earlier events with this name, most used first ("15:00"): the
    choices on "What time?"."""
    counts = Counter(f"{timezone.localtime(e.start):%H:%M}" for e in _same_title(title)[:30])
    return [t for t, _ in counts.most_common(limit)]


def clashes(start: datetime, end: datetime, exclude: int | None = None) -> list[Event]:
    """Timed events that overlap this time (all-day ones don't count as a clash),
    including a repeat's date."""
    from trackers.calendar import repeats

    plain = Event.objects.live().filter(rrule="", start__lt=end, end__gt=start)
    found = repeats.expand(start, end, plain)
    return [e for e in found if not e.all_day and e.pk != exclude]


def _undo(added, cancelled) -> int:
    """Remove events (telling the server later) and bring back cancelled ones (they are
    pushed again as new, since cancelling deleted them from the server)."""
    from trackers.calendar import sync
    from trackers.calendar.models import PendingDelete

    PendingDelete.objects.bulk_create(
        PendingDelete(href=e.href, etag=e.etag, title=e.title)
        for e in added.exclude(href="").exclude(cancelled_at__isnull=False)
    )
    removed, _ = added.delete()
    restored = cancelled.update(
        cancelled_at=None, cancelled_by_entry=None, cancelled_by_job=None, dirty=True
    )
    sync.flush_quietly()
    return removed + restored


def _undo_holidays(marked, cleared) -> int:
    """Unmark the days brigit marked, and mark again the ones it unmarked."""
    n = cleared.update(cleared_at=None, cleared_by_entry=None, cleared_by_job=None)
    removed, _ = marked.delete()
    return n + removed


def undo_entry(entry) -> int:
    """Remove the events an entry added and bring back the ones it cancelled; the same for
    days off."""
    from trackers.calendar.models import Holiday

    return _undo(
        Event.objects.filter(source_entry=entry), Event.objects.filter(cancelled_by_entry=entry)
    ) + _undo_holidays(
        Holiday.objects.filter(source_entry=entry), Holiday.objects.filter(cleared_by_entry=entry)
    )


def undo_job(job) -> int:
    from trackers.calendar.models import Holiday

    return _undo(
        Event.objects.filter(source_job=job), Event.objects.filter(cancelled_by_job=job)
    ) + _undo_holidays(
        Holiday.objects.filter(source_job=job), Holiday.objects.filter(cleared_by_job=job)
    )


def claim_records(entry, job) -> None:
    from trackers.calendar.models import Holiday

    for model, made, gone in (
        (Event, "source", "cancelled_by"),
        (Holiday, "source", "cleared_by"),
    ):
        model.objects.filter(**{f"{made}_entry": entry, f"{made}_job__isnull": True}).update(
            **{f"{made}_job": job}
        )
        model.objects.filter(**{f"{gone}_entry": entry, f"{gone}_job__isnull": True}).update(
            **{f"{gone}_job": job}
        )


def set_holidays(first: date, last: date, off: bool, entry=None, job=None) -> list[date]:
    """Mark (off) or unmark weekdays first..last. Returns the weekdays that changed."""
    from trackers.calendar.models import Holiday

    changed = []
    d = first
    while d <= last:
        if d.weekday() < 5:
            found = Holiday.objects.filter(day=d).first()
            if off and (found is None or found.cleared_at):
                if found:
                    found.delete()
                Holiday.objects.create(day=d, source_entry=entry, source_job=job)
                changed.append(d)
            elif not off and found and not found.cleared_at:
                found.cleared_at = timezone.now()
                found.cleared_by_entry, found.cleared_by_job = entry, job
                found.save(update_fields=["cleared_at", "cleared_by_entry", "cleared_by_job"])
                changed.append(d)
        d += timedelta(days=1)
    return changed


def holidays(first: date, last: date) -> set[date]:
    """Days off from first to last: every weekend, plus weekdays marked in Dagda."""
    from trackers.calendar.models import Holiday

    out = set(
        Holiday.objects.live().filter(day__gte=first, day__lte=last).values_list("day", flat=True)
    )
    d = first
    while d <= last:
        if d.weekday() >= 5:
            out.add(d)
        d += timedelta(days=1)
    return out


# --- Gym days (Phase 7): a planned gym event is ticked off by a workout that day ----------


@dataclass
class GymDay:
    """One calendar day's gym: the planned gym events, the workouts logged at the gym and
    at home, and a state: "done" (a workout at the gym was logged), "home" (only a session
    at home, Ben 8 Dec: it doesn't tick gym off, but the day isn't missed either),
    "planned" (still to come), "missed" (planned, the day has gone with no workout), or ""
    (nothing planned or done)."""

    day: date
    planned: list[Event] = field(default_factory=list)
    workouts: list = field(default_factory=list)
    home: list = field(default_factory=list)
    state: str = ""


def gym_days(first: date, last: date, today: date | None = None) -> dict[date, GymDay]:
    """Gym days from first to last. A gym event is one in a category that counts as gym
    (any of its categories); a repeating one counts on each of its dates. Ticks are worked
    out each time rather than stored, so a series ticks date by date and deleting a workout
    unticks its day. A workout on a day with nothing planned is still "done"."""
    from trackers.exercise.models import Workout

    today = today or timezone.localdate()
    span = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    out = {d: GymDay(d) for d in span}
    for e in between(first, last):
        if e.is_gym:
            for i in range((min(e.last_day, last) - max(e.first_day, first)).days + 1):
                out[max(e.first_day, first) + timedelta(days=i)].planned.append(e)
    # a workout counts on its Dagda day (05:00 to 05:00 by default), like everywhere
    # else, so a session that runs past midnight ticks the day it started (review 5)
    from dagda import days

    start, end = days.bounds(first)[0], days.bounds(last)[1]
    found = Workout.objects.filter(started_at__gte=start, started_at__lt=end)
    for w in found.order_by("started_at"):
        day = days.day_of(w.started_at)
        if day in out:
            (out[day].home if w.at_home else out[day].workouts).append(w)
    for g in out.values():
        g.state = gym_state(bool(g.planned), bool(g.workouts), g.day, today, bool(g.home))
    return out


def gym_state(planned: bool, done: bool, day: date, today: date, home: bool = False) -> str:
    if done:
        return "done"
    if home:
        return "home"
    if not planned:
        return ""
    return "missed" if day < today else "planned"


def gym_day(day: date, today: date | None = None) -> GymDay:
    return gym_days(day, day, today)[day]


# --- busy(day) (Phase 7 hook for Sleep and meal planning) ----------------------------------

EVENING = (17, 20)  # an event over these hours makes a busy evening (plan doc)
FREE_EVENING = (17, 22)  # the hours counted as free evening time
MEAL_WORDS = (
    "dinner", "lunch", "brunch", "breakfast", "tea", "supper", "meal", "restaurant",
    "takeaway", "eating", "food", "curry", "pizza", "bbq", "barbecue", "buffet",
)  # fmt: skip


@dataclass
class Busy:
    """How busy a calendar day is. Minutes are clock time with overlaps merged, so two
    events at once count once (unlike the Calendar page's "This week" bars)."""

    day: date
    events: list[Event]  # every live event touching the day, all-day ones too
    timed: list[Event]  # just the timed ones
    busy_minutes: int  # time inside timed events, overlaps counted once
    first_start: datetime | None  # the first timed event starting that day (early starts)
    last_end: datetime | None  # the last end of a timed event ending that day
    evening_busy: bool  # a timed event overlaps 17:00-20:00
    free_evening_minutes: int  # 17:00-22:00 not inside a timed event
    eating_out: list[Event]  # events whose title or category reads like a meal out
    gym: GymDay

    @property
    def busy_hours(self) -> float:
        return round(self.busy_minutes / 60, 1)


def _merged(spans: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    out: list[tuple[datetime, datetime]] = []
    for a, z in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], z))
        else:
            out.append((a, z))
    return out


def _minutes(spans) -> int:
    return round(sum((z - a).total_seconds() for a, z in spans) / 60)


def _clip(spans, a: datetime, z: datetime):
    return [(max(s, a), min(e, z)) for s, e in spans if s < z and e > a]


def _meal_like(e: Event) -> bool:
    words = " ".join([e.title, *(c.name for c in e.cats)]).casefold()
    return any(re.search(rf"\b{w}\b", words) for w in MEAL_WORDS)


def busy(day: date, today: date | None = None) -> Busy:
    """For one calendar day: its events, the time they fill (overlaps merged), the first
    start and last end, whether the evening is taken, the free evening time, any meals
    out, and the gym state. Meal planning and Sleep read this instead of the events."""
    localtime = timezone.localtime
    events = between(day, day)
    timed = [e for e in events if not e.all_day]
    d0, d1 = midnight(day), midnight(day + timedelta(days=1))
    spans = _merged(_clip([(e.start, e.end) for e in timed], d0, d1))

    def at(h: int) -> datetime:
        return d0 + timedelta(hours=h) if h < 24 else d1

    ev = _clip(spans, at(EVENING[0]), at(EVENING[1]))
    free = _clip(spans, at(FREE_EVENING[0]), at(FREE_EVENING[1]))
    return Busy(
        day=day,
        events=events,
        timed=timed,
        busy_minutes=_minutes(spans),
        first_start=min((localtime(e.start) for e in timed if e.start >= d0), default=None),
        last_end=max((localtime(e.end) for e in timed if e.end <= d1), default=None),
        evening_busy=bool(ev),
        free_evening_minutes=(FREE_EVENING[1] - FREE_EVENING[0]) * 60 - _minutes(free),
        eating_out=[e for e in events if _meal_like(e)],
        gym=gym_day(day, today),
    )

"""Plain functions for reading and writing events."""

from __future__ import annotations

from collections import Counter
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
    """ "Tue 08 Dec 15:00-15:30 Dentist (appointment) at Smile Dental" """
    text = f"{when(e)} {e.title}"
    if e.kind != Event.Kind.OTHER:
        text += f" ({e.kind})"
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
    return repeats.expand(start, end, plain.select_related("calendar"))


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

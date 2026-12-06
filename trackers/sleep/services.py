"""Plain functions for reading and writing nights."""

from __future__ import annotations

from datetime import date, timedelta

from django.utils import timezone

from dagda.days import bounds, day_of, day_start
from trackers.sleep.models import Night


def describe(n: Night) -> str:
    """ "Night to Sat 05 Dec: 23:10 to 07:05, 7 h 55 min (rough)" """
    asleep, woke = timezone.localtime(n.asleep_at), timezone.localtime(n.woke_at)
    text = f"Night to {day_of(woke):%a %d %b}: {asleep:%H:%M} to {woke:%H:%M}, {n.length}"
    return f"{text} ({n.quality})" if n.quality else text


def on(day: date) -> Night | None:
    """The night that ended on this day: the longest, if more than one (a nap)."""
    start, end = bounds(day)
    nights = Night.objects.filter(woke_at__gte=start, woke_at__lt=end)
    return max(nights, key=lambda n: n.minutes, default=None)


def recent(today: date, days: int = 14) -> list[Night]:
    since = day_start(today - timedelta(days=days - 1))
    return list(Night.objects.filter(woke_at__gte=since)[:40])


def undo_entry(entry) -> int:
    removed, _ = Night.objects.filter(source_entry=entry).delete()
    return removed


def undo_job(job) -> int:
    removed, _ = Night.objects.filter(source_job=job).delete()
    return removed


def claim_records(entry, job) -> None:
    Night.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)

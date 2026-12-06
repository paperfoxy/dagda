"""Plain functions for step totals. The Activity page and rings read steps through
`per_day`, so the phone's count wins over a typed one."""

from __future__ import annotations

from datetime import date, timedelta

from trackers.steps.models import StepDay


def per_day(first: date, last: date) -> dict[date, int]:
    """Each day's steps between two days (inclusive): the phone's count if it sent one,
    else the typed total. Days with neither are left out."""
    out: dict[date, int] = {}
    rows = StepDay.objects.filter(day__range=(first, last)).order_by("source")
    for row in rows:  # "device" sorts before "typed", so the phone's count is kept
        out.setdefault(row.day, row.count)
    return out


def on(day: date) -> int | None:
    return per_day(day, day).get(day)


def describe(row: StepDay) -> str:
    who = "" if row.source == StepDay.Source.TYPED else " (from the phone)"
    return f"{row.count:,} steps on {row.day:%a %d %b}{who}"


def recent(today: date, days: int = 14) -> list[StepDay]:
    return list(StepDay.objects.filter(day__gte=today - timedelta(days=days - 1)))


def undo_entry(entry) -> int:
    removed, _ = StepDay.objects.filter(source_entry=entry).delete()
    return removed


def undo_job(job) -> int:
    removed, _ = StepDay.objects.filter(source_job=job).delete()
    return removed


def claim_records(entry, job) -> None:
    StepDay.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)

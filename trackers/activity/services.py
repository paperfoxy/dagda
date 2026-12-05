"""Plain functions for reading and writing activities. Tools and views go through these."""

from __future__ import annotations

from datetime import date, timedelta

from django.db.models import Count
from django.utils import timezone

from dagda.days import bounds, day_of, day_start
from trackers.activity.models import Activity, normalise_kind


def describe(activity: Activity) -> str:
    """One line for brigit and the history page: "Walk on Sat 05 Dec, 14:10, 45 min, 3.2 km"."""
    when = timezone.localtime(activity.started_at)
    parts = [f"{activity.title} on {day_of(when):%a %d %b}, {when:%H:%M}"]
    if activity.minutes:
        parts.append(f"{'~' if activity.duration_estimated else ''}{activity.minutes} min")
    if activity.km:
        parts.append(f"{'~' if activity.distance_estimated else ''}{activity.km:g} km")
    if activity.effort:
        parts.append(activity.effort)
    text = ", ".join(parts)
    return f"{text} ({activity.notes})" if activity.notes else text


def known_kinds(limit: int = 30) -> list[str]:
    rows = Activity.objects.values("kind").annotate(n=Count("id")).order_by("-n", "kind")
    return [r["kind"] for r in rows[:limit]]


def recent(
    today: date, days: int = 14, kind: str | None = None, on: date | None = None
) -> list[Activity]:
    if on is not None:
        start, end = bounds(on)
        qs = Activity.objects.filter(started_at__gte=start, started_at__lt=end)
    else:
        qs = Activity.objects.filter(started_at__gte=day_start(today - timedelta(days=days - 1)))
    for word in normalise_kind(kind or "").split():
        qs = qs.filter(kind__contains=word)
    return list(qs.order_by("-started_at")[:40])


def undo_entry(entry) -> int:
    removed, _ = Activity.objects.filter(source_entry=entry).delete()
    return removed


def undo_job(job) -> int:
    removed, _ = Activity.objects.filter(source_job=job).delete()
    return removed


def claim_records(entry, job) -> None:
    Activity.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)


def week_totals(today: date) -> dict:
    """Minutes, km and count since Monday, plus the latest activity."""
    monday = day_start(today - timedelta(days=today.weekday()))
    week = list(Activity.objects.filter(started_at__gte=monday))
    return {
        "minutes": round(sum(a.duration_s or 0 for a in week) / 60),
        "km": round(sum(a.distance_m or 0 for a in week) / 1000, 1),
        "count": len(week),
        "last": Activity.objects.first(),
    }

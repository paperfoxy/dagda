"""Plain functions for step totals. The Activity page and rings read steps through
`per_day`, so the phone's count wins over a typed one."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from django.utils import timezone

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


# -- Health Connect ---------------------------------------------------------------------

LONG = timedelta(hours=20)  # a record this long is a whole day's total
MAX_BUCKET = 200_000  # more than this in one record is junk (and too big for SQLite)


def _bucket_day(start, end) -> date:
    """Hours go to their Dagda day. A whole-day total from Health Connect starts at local
    midnight, which the 5am rule would put on the day before, so it keeps its date."""
    from dagda.days import day_of

    if end - start >= LONG:
        return timezone.localtime(start).date()
    return day_of(start)


def _spread(counts: list[int]) -> bool:
    """A day's total spread evenly over its buckets, as HC Webhook does when the app on
    top in Health Connect writes one record a day: every bucket within a step of the
    others. Such a day has no real hours, so it keeps its calendar date (Ben, 6 Dec:
    the 5am start was pushing five hours of it onto the day before)."""
    return len(counts) >= 8 and max(counts) - min(counts) <= 1


def _settle(dates: set[date]) -> set[date]:
    """Put each calendar date's buckets on the right day: the calendar date when the
    date was spread evenly, else the Dagda day of each bucket. Returns the days touched."""
    from trackers.steps.models import StepBucket

    touched: set[date] = set()
    for d in dates:
        first = timezone.make_aware(datetime.combine(d, time.min))
        rows = list(
            StepBucket.objects.filter(start__gte=first, start__lt=first + timedelta(days=1))
        )
        even = _spread([b.count for b in rows if b.end - b.start < LONG])
        for b in rows:
            day = d if even else _bucket_day(b.start, b.end)
            touched.update({b.day, day})
            if b.day != day:
                b.day = day
                b.save(update_fields=["day"])
    return touched


def _retotal(days: set[date], user) -> None:
    from django.db.models import Sum

    from trackers.steps.models import StepBucket

    for day in days:
        total = StepBucket.objects.filter(day=day).aggregate(n=Sum("count"))["n"]
        if total is None:
            StepDay.objects.filter(day=day, source=StepDay.Source.DEVICE).delete()
        else:
            StepDay.objects.update_or_create(
                day=day, source=StepDay.Source.DEVICE, defaults={"count": total, "user": user}
            )


def save_health(records: list[dict], user) -> int:
    """HC Webhook `steps`: {count, start_time, end_time, metadata?}. Buckets (15 min, say) are
    keyed by their start (a resent bucket replaces the old one); raw records by id."""
    from django.db.models import Q

    from agent import health
    from trackers.steps.models import StepBucket

    days: set[date] = set()
    dates: set[date] = set()
    saved = 0
    for r in records:
        try:
            start, end = health.when(r, "start_time"), health.when(r, "end_time")
            count = int(health.number(r, "count"))
        except health.BadRecord:
            continue
        if not 0 <= count <= MAX_BUCKET or end < start:
            continue
        key = health.key(r, f"hc:steps:{start.isoformat()}")
        # Anything else covering the same time is replaced: the same hour sent again, or
        # counts saved at another resolution before HC Webhook's setting was changed
        # (Full, then 15 min, say), which would otherwise be added on top.
        stale = StepBucket.objects.filter(Q(external_key=key) | Q(start__lt=end, end__gt=start))
        days.update(stale.values_list("day", flat=True))
        stale.exclude(external_key=key).delete()
        day = _bucket_day(start, end)
        StepBucket.objects.update_or_create(
            external_key=key, defaults={"day": day, "start": start, "end": end, "count": count}
        )
        days.add(day)
        dates.add(timezone.localtime(start).date())
        saved += 1
    _retotal(days | _settle(dates), user)
    return saved


def forget_health(ids: list[str]) -> int:
    from agent import health
    from trackers.steps.models import StepBucket

    gone = StepBucket.objects.filter(external_key__in=health.keys(ids))
    days = set(gone.values_list("day", flat=True))
    removed, _ = gone.delete()
    _retotal(days, None)
    return removed


def hourly(day: date) -> list[int] | None:
    """Steps in each hour of a Dagda day (24 values, from the day's start), from the
    phone's buckets. None when the phone sent nothing for the day."""
    from dagda.days import bounds
    from trackers.steps.models import StepBucket

    start, end = bounds(day)
    buckets = list(StepBucket.objects.filter(day=day))
    if not buckets or _spread([b.count for b in buckets]):
        return None  # nothing from the phone, or only a day's total spread over the hours
    hours = [0] * 24
    for b in buckets:
        if b.end - b.start >= LONG:  # a whole-day total: no hours to show
            return None
        i = int((b.start - start).total_seconds() // 3600)
        hours[min(max(i, 0), 23)] += b.count
    return hours

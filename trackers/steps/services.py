"""Plain functions for step totals. The Activity page and rings read steps through
`per_day`, so the phone's count wins over a typed one."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, time, timedelta

from django.utils import timezone

from trackers.steps.models import StepDay

# Which total a day shows: one set by hand, else the phone's, else a typed one.
RANK = {StepDay.Source.SET: 0, StepDay.Source.DEVICE: 1, StepDay.Source.TYPED: 2}


def since_set(row: StepDay, phone: int | None) -> int:
    """Steps the phone added after a total was set by hand. Only the rest of that day
    counts: set after the day ended, nothing more is added."""
    from dagda.days import bounds

    if row.source != StepDay.Source.SET or phone is None or row.set_at is None:
        return 0
    if row.set_at >= bounds(row.day)[1]:
        return 0
    return max(0, phone - (row.phone_at or 0))


def shown(first: date, last: date) -> dict[date, dict]:
    """What each day between two days (inclusive) shows: {"row", "count", "phone",
    "added"}. "row" is the total that wins; with one set by hand, "added" is what the
    phone walked since and "count" includes it. Days with no total are left out."""
    rows: dict[date, list[StepDay]] = {}
    for row in StepDay.objects.filter(day__range=(first, last)):
        rows.setdefault(row.day, []).append(row)
    out: dict[date, dict] = {}
    for d, found in rows.items():
        found.sort(key=lambda r: RANK.get(r.source, 9))
        top = found[0]
        phone = next((r.count for r in found if r.source == StepDay.Source.DEVICE), None)
        added = since_set(top, phone)
        out[d] = {"row": top, "count": top.count + added, "phone": phone, "added": added}
    return out


def per_day(first: date, last: date) -> dict[date, int]:
    """Each day's steps between two days (inclusive): a total set by hand (plus what the
    phone added since), else the phone's count if it sent one, else the typed total.
    Days with none are left out."""
    return {d: v["count"] for d, v in shown(first, last).items()}


def on(day: date) -> int | None:
    return per_day(day, day).get(day)


def describe(row: StepDay) -> str:
    who = {StepDay.Source.DEVICE: " (from the phone)", StepDay.Source.SET: " (set by hand)"}
    return f"{row.count:,} steps on {row.day:%a %d %b}{who.get(row.source, '')}"


def set_by_hand(day: date, count: int, user=None, now: datetime | None = None) -> StepDay:
    """Override the day's total as it stands now. Syncs only touch the phone's own row,
    so this stays; what the phone adds from now on goes on top of it."""
    from dagda.days import bounds

    now = now or timezone.now()
    start, end = bounds(day)
    phone = StepDay.objects.filter(day=day, source=StepDay.Source.DEVICE).first()
    seen = None
    if now < end:  # the phone's count at this moment is only known at its next sync
        seen = min(phone.updated_at, now) if phone else start
    defaults = {
        "count": count,
        "set_at": now,
        "phone_at": phone.count if phone else 0,
        "phone_seen_at": seen,
    }
    if user is not None and getattr(user, "is_authenticated", False):
        defaults["user"] = user
    row, _ = StepDay.objects.update_or_create(day=day, source=StepDay.Source.SET, defaults=defaults)
    return row


def _settle_set(day: date, phone: int, now: datetime) -> None:
    """At the first sync after a total was set by hand, work out what the phone's count
    stood at when it was set, so only steps walked after that are added on top. The
    phone syncs now and then, so steps between its last sync and the moment it was set
    are already in the typed total: the count is taken as rising steadily between the
    two syncs (Ben, 11 Dec)."""
    row = StepDay.objects.filter(
        day=day, source=StepDay.Source.SET, phone_seen_at__isnull=False
    ).first()
    if row is None or row.set_at is None or now <= row.set_at:
        return
    before, base = row.phone_seen_at, row.phone_at or 0
    span = (now - before).total_seconds()
    share = (row.set_at - before).total_seconds() / span if span > 0 else 1
    row.phone_at = base + round(max(0, phone - base) * min(max(share, 0), 1))
    row.phone_seen_at = None
    row.save(update_fields=["phone_at", "phone_seen_at", "updated_at"])


def clear_by_hand(day: date) -> bool:
    """Drop the day's override, so it shows the phone's (or typed) total again."""
    removed, _ = StepDay.objects.filter(day=day, source=StepDay.Source.SET).delete()
    return bool(removed)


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
DAY_PART = timedelta(hours=2)  # a record from midnight this long is a day so far (Daily)
MAX_BUCKET = 200_000  # more than this in one record is junk (and too big for SQLite)


def _midnight(moment) -> bool:
    return timezone.localtime(moment).time() == time.min


def _whole_day(start, end) -> bool:
    """A day's total, not an N-minute bucket: a whole day (Daily resolution, or a record
    a day long), or today so far, which HC Webhook's Daily resolution sends from midnight
    to the time of the sync, or the oldest day of its 48-hour window, sent from the
    window's start to midnight. N-minute buckets are never this long."""
    length = end - start
    if length >= LONG:
        return True
    return length >= DAY_PART and (_midnight(start) or _midnight(end))


def _bucket_day(start, end) -> date:
    """Hours go to their Dagda day. A whole-day total from Health Connect starts at local
    midnight, which the 5am rule would put on the day before, so it keeps its date."""
    from dagda.days import day_of

    if _whole_day(start, end):
        return timezone.localtime(start).date()
    return day_of(start)


def _spread(counts: list[int], from_midnight: bool = False) -> bool:
    """A day's total spread evenly over its buckets, as HC Webhook does when the app on
    top in Health Connect writes one record a day: the buckets share one count, give or
    take a step. Such a day has no real hours, so it keeps its calendar date (Ben, 6 Dec:
    the 5am start was pushing five hours of it onto the day before).

    A bucket that was still going when HC Webhook synced is sent cut short, and is not
    always sent again whole (Ben's 6 Dec had 128 and 147 among 94 buckets of 155; 7 Dec
    ended on 46 among 53s, which failed the old check and put 00:00-05:00 on 6 Dec).
    So a few buckets may be lower, never higher. Early in the day there are few buckets
    yet: four or more running on from midnight with no gap are enough, as real steps
    stop while asleep."""
    if len(counts) < (4 if from_midnight else 8):
        return False
    common = Counter(counts).most_common(1)[0][0]
    if max(counts) > common + 1:
        return False
    level = sum(1 for n in counts if abs(n - common) <= 1)
    low = len(counts) - level
    return low <= max(1, len(counts) // 20)


def _even_date(rows) -> bool:
    """Whether a calendar date's buckets (any order) are one record spread evenly."""
    rows = sorted((b for b in rows if not _whole_day(b.start, b.end)), key=lambda b: b.start)
    if not rows:
        return False
    joined = _midnight(rows[0].start) and all(
        a.end >= b.start for a, b in zip(rows, rows[1:], strict=False)
    )
    return _spread([b.count for b in rows], from_midnight=joined)


def _settle(dates: set[date], bucket_model=None) -> set[date]:
    """Put each calendar date's buckets on the right day: the calendar date when the
    date was spread evenly, else the Dagda day of each bucket. Returns the days touched."""
    from trackers.steps.models import StepBucket

    model = bucket_model or StepBucket
    touched: set[date] = set()
    for d in dates:
        first = timezone.make_aware(datetime.combine(d, time.min))
        rows = list(model.objects.filter(start__gte=first, start__lt=first + timedelta(days=1)))
        even = _even_date(rows)
        for b in rows:
            day = d if even else _bucket_day(b.start, b.end)
            touched.update({b.day, day})
            if b.day != day:
                b.day = day
                b.save(update_fields=["day"])
    return touched


def _whole_record(day: date, rows) -> int | None:
    """The full count of a day spread evenly, or None for any other day.

    The app on top in Health Connect (Samsung Health, for Ben) writes one record per
    day running from midnight to midnight, and keeps raising its count. HC Webhook
    spreads it evenly over all 24 hours but only sends the buckets up to the time of
    the sync, so the buckets added up to the count times the share of the day gone by
    (Ben, 7 Dec: 4,020 at 19:00 while the phone said 5,088; 53 a quarter-hour x 96 =
    5,088). So the count is one bucket's share times the buckets in the whole day.
    Each bucket is rounded to a whole step, so this can be out by up to one step per
    bucket (about 1%)."""
    if not rows or any(_whole_day(b.start, b.end) for b in rows):
        return None
    if any(timezone.localtime(b.start).date() != day for b in rows):
        return None
    if not _even_date(rows):
        return None
    common = Counter(b.count for b in rows).most_common(1)[0][0]
    level = [b for b in rows if abs(b.count - common) <= 1]
    per_second = sum(b.count for b in level) / sum((b.end - b.start).total_seconds() for b in level)
    first = timezone.make_aware(datetime.combine(day, time.min))
    after = timezone.make_aware(datetime.combine(day + timedelta(days=1), time.min))
    return round(per_second * (after - first).total_seconds())


def _calendar_rows(d: date, bucket_model) -> list:
    first = timezone.make_aware(datetime.combine(d, time.min))
    return list(bucket_model.objects.filter(start__gte=first, start__lt=first + timedelta(days=1)))


def _dateless(rows) -> bool:
    """Whether a calendar date's buckets say nothing about when the steps were taken:
    one record spread evenly, or whole-day totals."""
    if not rows:
        return False
    return _even_date(rows) or all(_whole_day(b.start, b.end) for b in rows)


def _calendar_total(d: date, rows) -> int:
    return _whole_record(d, rows) or sum(b.count for b in rows)


def _early(d: date, total: int, reading_model) -> int:
    """Of a dateless calendar date's steps, those taken before its Dagda day started:
    the count at the last sync before then. Nothing is known without a sync in the
    small hours (or before readings were kept), so it all stays on the date."""
    from dagda.days import day_start

    if reading_model is None:
        return 0
    reading = (
        reading_model.objects.filter(date=d, seen_at__lte=day_start(d)).order_by("-seen_at").first()
    )
    return min(reading.count, total) if reading else 0


def _record_reading(d: date, rows, reading_model, now: datetime) -> None:
    """Keep what a dateless date's count stood at as of this sync. The sync is when the
    payload came in: at 15-minute resolution the last bucket also stops then, but at
    Full the record runs to midnight (Ben, 10 Dec: the time it arrives says when the
    steps since the last sync were taken). A date resent after it ended is as of its
    end."""
    if not _dateless(rows):
        return
    after = timezone.make_aware(datetime.combine(d + timedelta(days=1), time.min))
    seen = min(max(b.end for b in rows), after, now)
    reading_model.objects.update_or_create(
        date=d, seen_at=seen, defaults={"count": _calendar_total(d, rows)}
    )


def _day_total(day: date, buckets, readings) -> int | None:
    """A Dagda day's phone total. Buckets with real times are filed by the 5am rule. A
    dateless calendar date gives the day its steps less those walked before 5am, which
    go to the day before."""
    total = None
    own = _calendar_rows(day, buckets)
    own_dateless = _dateless(own)
    if own_dateless:
        whole = _calendar_total(day, own)
        total = whole - _early(day, whole, readings)
    others = buckets.objects.filter(day=day)
    if own_dateless:
        others = others.exclude(pk__in=[b.pk for b in own])
    counts = list(others.values_list("count", flat=True))
    if counts:
        total = (total or 0) + sum(counts)
    nxt = day + timedelta(days=1)
    following = _calendar_rows(nxt, buckets)
    if _dateless(following):
        early = _early(nxt, _calendar_total(nxt, following), readings)
        if early:
            total = (total or 0) + early
    return total


def _retotal(
    days: set[date], user, bucket_model=None, day_model=None, reading_model=None, now=None
) -> None:
    from trackers.steps.models import StepBucket, StepReading

    buckets = bucket_model or StepBucket
    totals = day_model or StepDay
    # Migrations from before readings were kept pass old models and no readings.
    readings = reading_model if (reading_model or bucket_model) else StepReading
    for day in days:
        total = _day_total(day, buckets, readings)
        if total is None:
            totals.objects.filter(day=day, source="device").delete()
        else:
            defaults = {"count": total}
            if user is not None:
                defaults["user"] = user
            totals.objects.update_or_create(day=day, source="device", defaults=defaults)
            if day_model is None:
                _settle_set(day, total, now or timezone.now())


def resettle(bucket_model=None, day_model=None, reading_model=None) -> int:
    """File every saved bucket again by the current rules and sum each day again (after a
    rule change; `manage.py resettle_steps`, and the 0004 migration). Returns the
    number of days whose total changed."""
    from trackers.steps.models import StepBucket, StepReading

    if bucket_model is None:
        reading_model = reading_model or StepReading
    buckets = bucket_model or StepBucket
    totals = day_model or StepDay
    starts = buckets.objects.values_list("start", flat=True)
    dates = {timezone.localtime(s).date() for s in starts}
    before = dict(totals.objects.filter(source="device").values_list("day", "count"))
    days = _settle(dates, buckets) | set(before) | {d - timedelta(days=1) for d in dates}
    _retotal(days, None, buckets, totals, reading_model)
    after = dict(totals.objects.filter(source="device").values_list("day", "count"))
    return sum(1 for d in set(before) | set(after) if before.get(d) != after.get(d))


def save_health(records: list[dict], user, now: datetime | None = None) -> int:
    """HC Webhook `steps`: {count, start_time, end_time, metadata?}. Buckets (15 min, say) are
    keyed by their start (a resent bucket replaces the old one); raw records by id."""
    from django.db.models import Q

    from agent import health
    from trackers.steps.models import StepBucket, StepReading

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
        if _whole_day(start, end) and not _midnight(start):
            # The oldest day of HC Webhook's 48-hour window, from the window's start to
            # midnight: only part of a day Dagda already has whole, so it would cut the
            # day short. Kept only when nothing earlier in that day is saved.
            if StepBucket.objects.filter(start__lt=start, end__gt=start).exists():
                continue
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
    settled = _settle(dates)
    for d in dates:
        _record_reading(d, _calendar_rows(d, StepBucket), StepReading, now or timezone.now())
    # A date's small hours count to the Dagda day before it.
    _retotal(days | settled | {d - timedelta(days=1) for d in dates}, user, now=now)
    return saved


def forget_health(ids: list[str]) -> int:
    from agent import health
    from trackers.steps.models import StepBucket

    gone = StepBucket.objects.filter(external_key__in=health.keys(ids))
    days = set(gone.values_list("day", flat=True))
    removed, _ = gone.delete()
    _retotal(days | {d - timedelta(days=1) for d in days}, None)
    return removed


def hourly(day: date) -> list[int] | None:
    """Steps in each hour of a Dagda day (24 values, from the day's start), from the
    phone's buckets. None when the phone sent nothing for the day."""
    from dagda.days import bounds
    from trackers.steps.models import StepBucket

    start, end = bounds(day)
    buckets = list(StepBucket.objects.filter(day=day))
    if not buckets or _even_date(buckets) or _dateless(_calendar_rows(day, StepBucket)):
        return None  # nothing from the phone, or only a day's total spread over the hours
    hours = [0] * 24
    for b in buckets:
        if _whole_day(b.start, b.end):  # a day's total: no hours to show
            return None
        i = int((b.start - start).total_seconds() // 3600)
        hours[min(max(i, 0), 23)] += b.count
    return hours

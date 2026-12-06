"""Plain functions for reading and writing nights."""

from __future__ import annotations

from datetime import date, timedelta

from django.utils import timezone

from dagda.days import bounds, day_of, day_start
from trackers.sleep.models import Night, stage_name


def describe(n: Night) -> str:
    """ "Night to Sat 05 Dec: 23:10 to 07:05, 7 h 55 min (rough)" """
    asleep, woke = timezone.localtime(n.asleep_at), timezone.localtime(n.woke_at)
    text = f"Night to {day_of(woke):%a %d %b}: {asleep:%H:%M} to {woke:%H:%M}, {n.length}"
    return f"{text} ({n.quality})" if n.quality else text


def on(day: date) -> Night | None:
    """The night that ended on this day: the longest, if more than one (a nap). A night
    from the phone wins over a typed one (Ben: synced data takes precedence)."""
    start, end = bounds(day)
    return pick(list(Night.objects.filter(woke_at__gte=start, woke_at__lt=end)))


def pick(nights: list[Night]) -> Night | None:
    """Of one day's nights: the phone's first, then the longest."""
    synced = [n for n in nights if n.source == Night.Source.DEVICE]
    nights = synced or nights
    return max(nights, key=lambda n: n.in_bed_minutes, default=None)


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


# -- Health Connect ---------------------------------------------------------------------


def save_health(records: list[dict], user) -> int:
    """HC Webhook `sleep`: {session_end_time, duration_seconds, stages: [{stage,
    start_time, end_time, duration_seconds}], metadata}. Keyed by Health Connect id."""
    from agent import health

    saved = 0
    for r in records:
        try:
            woke = health.when(r, "session_end_time")
            seconds = health.number(r, "duration_seconds")
        except health.BadRecord:
            continue
        if seconds <= 0:
            continue
        stages = []
        for s in r.get("stages") or []:
            try:
                stages.append(
                    {
                        "stage": stage_name(s.get("stage", "")),
                        "start": health.when(s, "start_time").isoformat(),
                        "end": health.when(s, "end_time").isoformat(),
                    }
                )
            except (health.BadRecord, AttributeError):
                continue
        fields = {
            "asleep_at": woke - timedelta(seconds=seconds),
            "woke_at": woke,
            "stages": stages,
            "source": Night.Source.DEVICE,
            "user": user,
        }
        key = health.key(r, f"hc:sleep:{woke.isoformat()}")
        Night.objects.update_or_create(external_key=key, defaults=fields)
        saved += 1
    return saved


def forget_health(ids: list[str]) -> int:
    from agent import health

    removed, _ = Night.objects.filter(external_key__in=health.keys(ids)).delete()
    return removed

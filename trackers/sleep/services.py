"""Plain functions for reading and writing nights."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from django.utils import timezone

from dagda.days import day_start
from trackers.sleep.models import NIGHT_FROM_H, Night, stage_name


def describe(n: Night) -> str:
    """ "Night to Sat 05 Dec: 23:10 to 07:05, 7 h 55 min (rough)" """
    asleep, woke = timezone.localtime(n.asleep_at), timezone.localtime(n.woke_at)
    what = f"Nap on {n.day:%a %d %b}" if n.is_nap else f"Night to {n.day:%a %d %b}"
    text = f"{what}: {asleep:%H:%M} to {woke:%H:%M}, {n.length}"
    return f"{text} ({n.quality})" if n.quality else text


def _length(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return f"{h} h {m:02d} min" if m else f"{h} h"


@dataclass
class SleepDay:
    """One day's sleep (Ben, 7 Dec): the night's pieces (everything that ended from 18:00
    the evening before to 14:00), added up, and the afternoon's naps apart."""

    day: date
    pieces: list[Night] = field(default_factory=list)
    naps: list[Night] = field(default_factory=list)

    @property
    def minutes(self) -> int:
        return sum(n.minutes for n in self.pieces)

    @property
    def hours(self) -> float:
        return round(self.minutes / 60, 1)

    @property
    def length(self) -> str:
        return _length(self.minutes)

    @property
    def nap_minutes(self) -> int:
        return sum(n.minutes for n in self.naps)

    @property
    def nap_length(self) -> str:
        return _length(self.nap_minutes)

    @property
    def asleep_at(self):
        return self.pieces[0].asleep_at if self.pieces else None

    @property
    def woke_at(self):
        return self.pieces[-1].woke_at if self.pieces else None


def _prefer_phone(nights: list[Night]) -> list[Night]:
    """The phone's sleep wins over typed sleep (Ben: synced data takes precedence)."""
    synced = [n for n in nights if n.source == Night.Source.DEVICE]
    return sorted(synced or nights, key=lambda n: n.asleep_at)


def group(nights) -> dict[date, SleepDay]:
    """Sleeps by the day they count to, as SleepDays."""
    by_day: dict[date, list[Night]] = {}
    for n in nights:
        by_day.setdefault(n.day, []).append(n)
    out = {}
    for d, ns in by_day.items():
        out[d] = SleepDay(
            d,
            pieces=_prefer_phone([n for n in ns if not n.is_nap]),
            naps=_prefer_phone([n for n in ns if n.is_nap]),
        )
    return out


def between(first: date, last: date) -> dict[date, SleepDay]:
    """Each day's sleep from first to last, inclusive (days with none left out)."""
    lo = datetime.combine(
        first - timedelta(days=1), time(NIGHT_FROM_H), timezone.get_current_timezone()
    )
    hi = datetime.combine(last, time(NIGHT_FROM_H), timezone.get_current_timezone())
    return group(Night.objects.filter(woke_at__gte=lo, woke_at__lt=hi))


def on(day: date) -> SleepDay | None:
    """The night that ended on this morning, every piece of it added up; None if no
    night (naps alone don't make one)."""
    found = between(day, day).get(day)
    return found if found and found.pieces else None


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

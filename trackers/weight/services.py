"""Plain functions for reading and writing weigh-ins. Tools, views and the Health
Connect sync (later in Phase 6) go through these."""

from __future__ import annotations

from datetime import date, timedelta

from django.utils import timezone

from dagda.days import day_of, day_start
from trackers.weight.models import WeighIn

LB_KG = 0.45359237
ST_LB = 14


def to_kg(value: float, unit: str, pounds: float = 0) -> float:
    """kg from kg, lb, or stone (with any extra pounds: 13 st 2 lb)."""
    unit = unit.lower()
    if unit == "kg":
        return value
    if unit == "lb":
        return value * LB_KG
    if unit == "st":
        return (value * ST_LB + pounds) * LB_KG
    raise ValueError("unit must be kg, lb or st.")


def _n(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def describe(w: WeighIn) -> str:
    """One line: "Weigh-in Sat 05 Dec, 07:10: 130.2 kg, fat 55 kg (42.2%), muscle 37 kg"."""
    when = timezone.localtime(w.measured_at)
    parts = [f"{_n(w.weight_kg)} kg"]
    if w.fat_kg is not None:
        parts.append(f"fat {_n(w.fat_kg)} kg ({_n(w.fat_pct)}%)")
    if w.muscle_kg is not None:
        parts.append(f"muscle {_n(w.muscle_kg)} kg")
    if w.water_pct is not None:
        water = f"water {_n(w.water_pct)}%"
        cells = [
            f"{label} {_n(v)}%"
            for label, v in (("intra", w.water_intra_pct), ("extra", w.water_extra_pct))
            if v is not None
        ]
        parts.append(f"{water} ({', '.join(cells)})" if cells else water)
    if w.metabolic_age is not None:
        parts.append(f"metabolic age {w.metabolic_age}")
    if w.metabolic_rate_kcal is not None:
        parts.append(f"metabolic rate {w.metabolic_rate_kcal} kcal")
    text = f"Weigh-in {day_of(when):%a %d %b}, {when:%H:%M}: " + ", ".join(parts)
    return f"{text} ({w.notes})" if w.notes else text


def latest(user=None) -> WeighIn | None:
    """The newest weigh-in: the person's own, else any (Dagda is single-user)."""
    qs = WeighIn.objects.all()
    if user is not None and getattr(user, "pk", None):
        own = qs.filter(user=user).first()
        if own:
            return own
    return qs.first()


def recent(today: date, days: int = 90) -> list[WeighIn]:
    since = day_start(today - timedelta(days=days - 1))
    return list(WeighIn.objects.filter(measured_at__gte=since)[:40])


def undo_entry(entry) -> int:
    removed, _ = WeighIn.objects.filter(source_entry=entry).delete()
    return removed


def undo_job(job) -> int:
    removed, _ = WeighIn.objects.filter(source_job=job).delete()
    return removed


def claim_records(entry, job) -> None:
    WeighIn.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)

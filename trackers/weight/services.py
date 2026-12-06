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


# -- Health Connect ---------------------------------------------------------------------

SAME_READING = timedelta(minutes=15)  # body fat and weight from one go on the scales


def save_health(records: list[dict], user) -> int:
    """HC Webhook `weight`: {kilograms, time, metadata}. Keyed by Health Connect id."""
    from agent import health

    saved = 0
    for r in records:
        try:
            at, kg = health.when(r, "time"), health.number(r, "kilograms")
        except health.BadRecord:
            continue
        if not 20 <= kg <= 400:
            continue
        key = health.key(r, f"hc:weight:{at.isoformat()}")
        row = WeighIn.objects.filter(external_key=key).first() or same_go(at, typed=True)
        if row is None:
            row = WeighIn(user=user)
        # The phone's weight and time win; typed body composition on the row stays.
        row.external_key = key
        row.measured_at = at
        row.weight_kg = round(kg, 2)
        row.source = WeighIn.Source.DEVICE
        row.save()
        saved += 1
    return saved


SAME_GO = timedelta(hours=2)  # a typed weigh-in this close to the phone's is the same one


def same_go(at, *, typed: bool) -> WeighIn | None:
    """The other half of one go on the scales (review 4): for a phone weigh-in, a typed
    one within 2 hours that no phone record has claimed; for a typed one, the phone's."""
    near = WeighIn.objects.filter(measured_at__gte=at - SAME_GO, measured_at__lte=at + SAME_GO)
    if typed:
        near = near.filter(source=WeighIn.Source.TYPED, external_key__isnull=True)
    else:
        near = near.filter(source=WeighIn.Source.DEVICE)
    return min(near, key=lambda w: abs(w.measured_at - at), default=None)


def _reading(at):
    """The phone weigh-in taken with this reading (within 15 minutes), if any."""
    return (
        WeighIn.objects.filter(
            source=WeighIn.Source.DEVICE,
            measured_at__gte=at - SAME_READING,
            measured_at__lte=at + SAME_READING,
        )
        .order_by("measured_at")
        .first()
    )


def save_body_fat(records: list[dict], user) -> int:
    """HC Webhook `body_fat`: {percentage, time}. Joins the weigh-in from the same go on
    the scales as fat in kg; skipped when there is no such weigh-in."""
    from agent import health

    saved = 0
    for r in records:
        try:
            at, pct = health.when(r, "time"), health.number(r, "percentage")
        except health.BadRecord:
            continue
        w = _reading(at)
        if w is None or not 0 < pct < 80:
            continue
        w.fat_kg = round(w.weight_kg * pct / 100, 1)
        w.save(update_fields=["fat_kg"])
        saved += 1
    return saved


def save_metabolic_rate(records: list[dict], user) -> int:
    """HC Webhook `basal_metabolic_rate`: {watts, time}, as kcal a day on the weigh-in
    from the same go on the scales."""
    from agent import health

    saved = 0
    for r in records:
        try:
            at, watts = health.when(r, "time"), health.number(r, "watts")
        except health.BadRecord:
            continue
        w = _reading(at)
        if w is None or watts <= 0:
            continue
        w.metabolic_rate_kcal = round(watts * 86400 / 4184)
        w.save(update_fields=["metabolic_rate_kcal"])
        saved += 1
    return saved


def forget_health(ids: list[str]) -> int:
    from agent import health

    removed, _ = WeighIn.objects.filter(external_key__in=health.keys(ids)).delete()
    return removed

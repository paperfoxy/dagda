"""The weight goal (Phase 9, 0.9.3): a target kg by a date (Ben, 11 Dec: option 4a).

Weigh-ins are few and noisy (the gym's scales, now and then), so the goal is judged by
the trend: the average of the weigh-ins in the 20 days up to the latest (the Body page's
trend line), and the rate is a straight line fitted through the last 6 weeks of them.

The kcal goal never changes by itself (5a): `suggested_kcal` works out an intake that
would reach the target on time, from what was eaten and how the weight moved over the
last 4 weeks, and the person accepts it or not."""

from __future__ import annotations

from datetime import date, timedelta

from dagda import days
from trackers.goals.models import Goal
from trackers.weight.models import WeighIn

TREND_DAYS = 20  # as trackers/weight/body.py
RATE_WEEKS = 6
KCAL_PER_KG = 7700
INTAKE_DAYS = 28
MIN_INTAKE_DAYS = 14  # days with meals logged before an intake average is trusted
MAX_KG_A_WEEK = 1.0  # a suggestion never aims faster than this
KCAL_FLOOR = 1500  # nor lower than this


def _rows(first: date, last: date) -> list[tuple[date, float]]:
    found = WeighIn.objects.filter(
        measured_at__gte=days.bounds(first)[0], measured_at__lt=days.bounds(last)[1]
    ).order_by("measured_at")
    return [(days.day_of(at), kg) for at, kg in found.values_list("measured_at", "weight_kg")]


def trend_now(today: date | None = None) -> float | None:
    """The trend weight: the average of the weigh-ins in the 20 days up to the latest one
    (on or before today). None with no weigh-ins at all."""
    today = today or days.today()
    latest = (
        WeighIn.objects.filter(measured_at__lt=days.bounds(today)[1])
        .order_by("-measured_at")
        .first()
    )
    if latest is None:
        return None
    near = [kg for _, kg in _rows(latest.day - timedelta(days=TREND_DAYS), latest.day)]
    return round(sum(near) / len(near), 2)


def rate_per_week(today: date | None = None, weeks: int = RATE_WEEKS) -> float | None:
    """kg a week (negative = losing): the slope of a straight line through the weigh-ins
    of the last few weeks. None with under two of them, or all within a week."""
    today = today or days.today()
    rows = _rows(today - timedelta(weeks=weeks), today)
    if len(rows) < 2 or (rows[-1][0] - rows[0][0]).days < 7:
        return None
    xs = [(d - rows[0][0]).days for d, _ in rows]
    ys = [kg for _, kg in rows]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    spread = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / spread
    return round(slope * 7, 2)


def outlook(goal: Goal, today: date | None = None) -> dict:
    """Where a weight goal stands: now (trend), to go, weeks left, the pace needed and the
    pace lately, when the trend gets there at that pace, and a state:
    reached, on_track, behind, no_data (too few weigh-ins for a pace) or overdue."""
    today = today or days.today()
    now = trend_now(today)
    out: dict = {"target": goal.target, "due": goal.due, "now": now, "start": goal.start_value}
    if now is None or goal.due is None:
        return out | {"state": "no_data"}
    losing = goal.direction == Goal.Direction.AT_MOST
    to_go = round(now - goal.target if losing else goal.target - now, 2)
    weeks_left = (goal.due - today).days / 7
    rate = rate_per_week(today)
    out |= {
        "to_go": max(to_go, 0),
        "weeks_left": round(weeks_left, 1),
        "rate": rate,
        "needed": round(-to_go / weeks_left if losing else to_go / weeks_left, 2)
        if weeks_left > 0
        else None,
        "eta": None,
    }
    if goal.start_value is not None:
        span = abs(goal.start_value - goal.target)
        out["percent"] = round(min(max(1 - to_go / span, 0), 1) * 100) if span else 100
    if to_go <= 0:
        return out | {"state": "reached", "percent": 100}
    if weeks_left <= 0:
        return out | {"state": "overdue"}
    if rate is None:
        return out | {"state": "no_data"}
    toward = -rate if losing else rate
    if toward > 0:
        out["eta"] = today + timedelta(days=round(to_go / toward * 7))
    on_time = out["eta"] is not None and out["eta"] <= goal.due
    return out | {"state": "on_track" if on_time else "behind"}


def suggested_kcal(goal: Goal, today: date | None = None) -> dict | None:
    """A daily kcal that would reach the weight goal on time (Ben: shown, never applied
    by itself). Upkeep = average intake over the last 4 weeks minus what the weight
    change says was stored; the suggestion adds the change still needed a day, at most
    1 kg a week, and never goes under 1,500. None without enough meals logged (14 of
    the 28 days) or weigh-ins (two, a week or more apart) to work it out."""
    from trackers.goals.services import metric

    today = today or days.today()
    if goal.due is None or goal.due <= today:
        return None
    first = today - timedelta(days=INTAKE_DAYS)
    eaten = metric("kcal").values(first, today - timedelta(days=1))
    rate = rate_per_week(today, weeks=INTAKE_DAYS // 7)
    now = trend_now(today)
    if len(eaten) < MIN_INTAKE_DAYS or rate is None or now is None:
        return None
    intake = sum(eaten.values()) / len(eaten)
    upkeep = intake - rate / 7 * KCAL_PER_KG
    weeks_left = (goal.due - today).days / 7
    needed = (goal.target - now) / weeks_left  # kg a week, negative = losing
    needed = max(min(needed, MAX_KG_A_WEEK), -MAX_KG_A_WEEK)
    kcal = max(round((upkeep + needed / 7 * KCAL_PER_KG) / 50) * 50, KCAL_FLOOR)
    return {
        "kcal": kcal,
        "upkeep": round(upkeep / 10) * 10,
        "intake": round(intake),
        "days": len(eaten),
        "needed": round(needed, 2),
    }

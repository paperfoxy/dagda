"""What the Activity page measures, for goals (Phase 9): minutes active a day (Gym and
Out and about together) and calories burned by them."""

from __future__ import annotations

from datetime import date

from agent.contract import Metric
from dagda.days import day_of


def _days(first: date, last: date) -> dict[date, dict]:
    from journal.models import body_weight_kg
    from trackers.activity.calories import annotate
    from trackers.activity.overview import _range, gym_minutes
    from trackers.exercise.calories import annotate_workout

    weight = body_weight_kg()
    gyms, outs = _range(first, last)
    gyms = list(gyms.prefetch_related("exercises__exercise", "exercises__sets", "watch_sessions"))
    outs = annotate(list(outs), weight)
    out: dict[date, dict] = {}
    for w in gyms:
        annotate_workout(w, weight)
        d = out.setdefault(day_of(w.started_at), {"min": 0, "kcal": 0.0})
        d["min"] += gym_minutes(w)
        d["kcal"] += w.kcal or 0
    for a in outs:
        d = out.setdefault(day_of(a.started_at), {"min": 0, "kcal": 0.0})
        d["min"] += a.minutes or 0
        d["kcal"] += a.kcal or 0
    return out


def active_minutes(first: date, last: date) -> dict[date, float]:
    return {d: v["min"] for d, v in _days(first, last).items() if v["min"]}


def kcal_burned(first: date, last: date) -> dict[date, float]:
    from journal.models import body_weight_kg

    if not body_weight_kg():  # no weigh-in, no calorie estimates
        return {}
    return {d: round(v["kcal"]) for d, v in _days(first, last).items() if v["kcal"]}


def metrics() -> list[Metric]:
    return [
        Metric(
            "active_min", "Active minutes", "min", active_minutes, default=30, blank_is_zero=True
        ),
        Metric(
            "kcal_burned",
            "Calories burned",
            "kcal",
            kcal_burned,
            default=500,
            step=10,
            blank_is_zero=True,
        ),
    ]

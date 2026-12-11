"""What the gym tracker can measure, for goals (Phase 9): gym visits a week (days with a
lifted workout at the gym; sessions at home don't count, Ben 8 Dec)."""

from __future__ import annotations

from datetime import date, timedelta

from agent.contract import Metric
from dagda.days import day_of, week_start


def visits(first: date, last: date) -> dict[date, float]:
    from trackers.exercise.page import _between, is_gym_visit

    first, last = week_start(first), week_start(last) + timedelta(days=6)
    days: set[date] = set()
    for w in _between(first, last).prefetch_related("exercises__exercise", "exercises__sets"):
        if is_gym_visit(w):
            days.add(day_of(w.started_at))
    out: dict[date, float] = {}
    for d in days:
        out[week_start(d)] = out.get(week_start(d), 0) + 1
    return out


def metrics() -> list[Metric]:
    return [
        Metric(
            "gym_visits",
            "Gym visits",
            "visits",
            visits,
            period=Metric.WEEK,
            default=4,
            blank_is_zero=True,
        )
    ]

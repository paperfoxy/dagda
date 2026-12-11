"""What the weight tracker can measure, for goals (Phase 9): each day's last weigh-in.
There is no default weight goal: one exists only once it is set."""

from __future__ import annotations

from datetime import date

from agent.contract import Metric
from dagda.days import bounds, day_of
from trackers.weight.models import WeighIn


def per_day(first: date, last: date) -> dict[date, float]:
    rows = WeighIn.objects.filter(
        measured_at__gte=bounds(first)[0], measured_at__lt=bounds(last)[1]
    ).order_by("measured_at")
    return {day_of(at): round(kg, 2) for at, kg in rows.values_list("measured_at", "weight_kg")}


def metrics() -> list[Metric]:
    return [Metric("weight", "Weight", "kg", per_day, direction=Metric.AT_MOST, step=0.1)]

"""What the water tracker can measure, for goals (Phase 9): ml drunk a day."""

from __future__ import annotations

from datetime import date

from agent.contract import Metric
from dagda.days import bounds, day_of
from trackers.water.models import Drink


def per_day(first: date, last: date) -> dict[date, float]:
    out: dict[date, float] = {}
    drinks = Drink.objects.filter(drunk_at__gte=bounds(first)[0], drunk_at__lt=bounds(last)[1])
    for at, ml in drinks.values_list("drunk_at", "ml"):
        d = day_of(at)
        out[d] = out.get(d, 0) + (ml or 0)
    return out


def metrics() -> list[Metric]:
    return [
        Metric(
            "water",
            "Water",
            "ml",
            per_day,
            default=2500,
            step=50,
            blank_is_zero=True,
            rest_days=False,
        )
    ]

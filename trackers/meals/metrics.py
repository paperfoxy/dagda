"""What the meals tracker can measure, for goals (Phase 9): the day's kcal and macros."""

from __future__ import annotations

from datetime import date

from agent.contract import Metric
from trackers.meals.services import meals_between


def _nutrient(attr: str):
    def values(first: date, last: date) -> dict[date, float]:
        out: dict[date, float] = {}
        for meal in meals_between(first, last):
            out[meal.date] = out.get(meal.date, 0) + getattr(meal.nutrition(), attr)
        return {d: round(v, 1) for d, v in out.items()}

    return values


def metrics() -> list[Metric]:
    # Ben (11 Dec): kcal, carbs and fat are "at most", protein "at least", as the
    # gauges already turn red over the target.
    return [
        Metric(
            "kcal", "Calories", "kcal", _nutrient("kcal"), direction=Metric.AT_MOST, default=2000
        ),
        Metric("protein", "Protein", "g", _nutrient("protein_g"), default=150),
        Metric("carbs", "Carbs", "g", _nutrient("carbs_g"), direction=Metric.AT_MOST, default=250),
        Metric("fat", "Fat", "g", _nutrient("fat_g"), direction=Metric.AT_MOST, default=70),
    ]

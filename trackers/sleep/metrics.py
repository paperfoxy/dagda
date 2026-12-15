"""What the sleep tracker can measure, for goals (Phase 9): hours slept each night,
counted to the morning it ended (naps on their own don't count)."""

from __future__ import annotations

from datetime import date

from agent.contract import Metric
from trackers.sleep.services import between


def hours(first: date, last: date) -> dict[date, float]:
    return {d: s.hours for d, s in between(first, last).items() if s.pieces}


def metrics() -> list[Metric]:
    return [Metric("sleep", "Sleep", "h", hours, default=8, step=0.25, rest_days=False)]

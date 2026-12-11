"""What the steps tracker can measure, for goals (Phase 9): steps a day."""

from __future__ import annotations

from agent.contract import Metric
from trackers.steps.services import per_day


def metrics() -> list[Metric]:
    return [Metric("steps", "Steps", "steps", per_day, default=10000, step=100)]

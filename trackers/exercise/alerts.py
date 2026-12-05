"""Exercise's alert types (Phase 5). Off until switched on in Settings → Alerts."""

from __future__ import annotations

from datetime import datetime, time

from django.urls import reverse
from django.utils import timezone

from agent.contract import AlertEvent, AlertParam, AlertType
from dagda import days
from trackers.exercise.models import Workout


def _no_workout(now: datetime, params: dict[str, int]) -> list[AlertEvent]:
    """Once a day, from the chosen hour, if the last workout is `days` or more days old."""
    local = timezone.localtime(now)
    if local.time() < time(params.get("hour", 17)):
        return []
    last = Workout.objects.order_by("-started_at").values_list("started_at", flat=True).first()
    if last is None:
        return []
    today = days.today(now)
    last = days.day_of(last)
    gap = (today - last).days
    if gap < params.get("days", 4):
        return []
    return [
        AlertEvent(
            f"No workout for {gap} days. The last one was {last:%a %-d %b}.",
            url=reverse("exercise:workout_list"),
            dedupe=today.isoformat(),
        )
    ]


ALERT_TYPES = [
    AlertType(
        "no_workout",
        "No workout lately",
        "A nudge when it has been a while since your last workout.",
        default_on=False,
        params=[
            AlertParam("days", "After", 4, "days", 1, 30),
            AlertParam("hour", "Not before", 17, ":00", 0, 23),
        ],
        check=_no_workout,
    ),
]

"""Meals' alert types (Phase 5). Off until switched on in Settings → Alerts."""

from __future__ import annotations

from datetime import datetime, time

from django.urls import reverse
from django.utils import timezone

from agent.contract import AlertEvent, AlertParam, AlertType
from dagda import days
from trackers.meals.models import Meal


def _nothing_logged(now: datetime, params: dict[str, int]) -> list[AlertEvent]:
    """Once a day at the chosen hour, if no meal has been logged for today."""
    local = timezone.localtime(now)
    if local.time() < time(params.get("hour", 20)):
        return []
    if Meal.objects.filter(date=days.today(now)).exists():
        return []
    return [
        AlertEvent(
            "Nothing logged to eat today yet.",
            url=reverse("meals:today"),
            dedupe=days.today(now).isoformat(),
        )
    ]


ALERT_TYPES = [
    AlertType(
        "nothing_logged",
        "No meals logged",
        "A reminder in the evening when nothing has been logged to eat that day.",
        default_on=False,
        params=[AlertParam("hour", "At", 20, ":00", 0, 23)],
        check=_nothing_logged,
    ),
]

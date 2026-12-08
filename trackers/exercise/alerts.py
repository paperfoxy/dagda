"""Exercise's alert types (Phase 5). Off until switched on in Settings → Alerts."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from django.urls import reverse
from django.utils import timezone

from agent.contract import AlertEvent, AlertParam, AlertType
from dagda import days
from trackers.exercise.models import Workout


def _calendar_gym(last: date, today: date, now: datetime) -> tuple[bool, list[date]]:
    """From the Calendar (if it's on): whether a gym event is still to come today, and the
    planned gym days since the last workout that went by with none logged."""
    from agent.registry import registry

    if registry.get("calendar") is None:
        return False, []
    from trackers.calendar import services

    first = last + timedelta(days=1)
    gyms = services.gym_days(min(first, today), today, today)
    later = any(e.start > now for e in gyms[today].planned)
    missed = [d for d, g in gyms.items() if g.state == "missed" and d >= first]
    return later, missed


def _no_workout(now: datetime, params: dict[str, int]) -> list[AlertEvent]:
    """Once a day, from the chosen hour, if the last workout is `days` or more days old.
    With the Calendar on it waits while a gym event is still to come today, and names the
    planned gym days that went by since the last workout (Phase 7)."""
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
    planned_today, missed = _calendar_gym(last, today, now)
    if planned_today:
        return []  # gym is on the calendar for later today: no nudge yet
    text = f"No workout for {gap} days. The last one was {last:%a %-d %b}."
    if missed:
        names = [f"{d:%a %-d}" for d in missed]
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        text += f" Planned gym missed on {listed}."
    return [
        AlertEvent(
            text,
            url=reverse("exercise:workout_list"),
            dedupe=today.isoformat(),
        )
    ]


ALERT_TYPES = [
    AlertType(
        "no_workout",
        "No workout lately",
        "A nudge when it has been a while since your last workout. With the Calendar on, it "
        "waits for gym planned later today and names planned gym days you missed.",
        default_on=False,
        params=[
            AlertParam("days", "After", 4, "days", 1, 30),
            AlertParam("hour", "Not before", 17, ":00", 0, 23),
        ],
        check=_no_workout,
    ),
]

"""Reading and setting goals. Everything here is plain Python: no brigit call."""

from __future__ import annotations

from datetime import date, timedelta

from django.db import transaction
from django.db.models import Q

from agent.contract import Metric
from dagda import days
from trackers.goals.models import Goal, RestDay

# Settings form fields and the metric each one sets (until the Goals page, 0.9.4).
SETTINGS_FIELDS = {
    "kcal_target": "kcal",
    "protein_target_g": "protein",
    "carbs_target_g": "carbs",
    "fat_target_g": "fat",
    "steps_goal": "steps",
    "active_min_goal": "active_min",
    "kcal_burned_goal": "kcal_burned",
    "gym_visits_goal": "gym_visits",
    "water_goal_ml": "water",
    "sleep_goal_h": "sleep",
}


def metrics() -> dict[str, Metric]:
    """Every metric any installed tracker offers, by key (hidden trackers too, so a page
    never loses its goal when a tracker is switched off)."""
    from agent.registry import registry

    return {m.key: m for t in registry.all() for m in t.metrics()}


def metric(key: str) -> Metric | None:
    return metrics().get(key)


def _default(m: Metric) -> Goal | None:
    if m.default is None:
        return None
    return Goal(metric=m.key, target=m.default, direction=m.direction, period=m.period)


def goal_on(key: str, day: date | None = None) -> Goal | None:
    """The goal that held for a metric on a day (today by default): the saved one, else
    the metric's default goal (unsaved), else None."""
    day = day or days.today()
    found = (
        Goal.objects.filter(metric=key)
        .filter(Q(starts_on__isnull=True) | Q(starts_on__lte=day))
        .filter(Q(ends_on__isnull=True) | Q(ends_on__gte=day))
        .order_by("-starts_on")
        .first()
    )
    if found is not None:
        return found
    m = metric(key)
    return _default(m) if m else None


def target(key: str, day: date | None = None) -> float | None:
    goal = goal_on(key, day)
    return goal.target if goal else None


def history(key: str) -> list[Goal]:
    return list(Goal.objects.filter(metric=key).order_by("starts_on"))


@transaction.atomic
def set_goal(
    key: str,
    value: float,
    *,
    direction: str | None = None,
    from_day: date | None = None,
    due: date | None = None,
) -> Goal:
    """Set a metric's goal from a day on (today by default). The goal that held before
    ends the day before, so earlier days keep theirs; one starting that same day is
    replaced. Setting the goal it already has changes nothing."""
    m = metric(key)
    if m is None:
        raise ValueError(f"Nothing measures {key!r}.")
    from_day = from_day or days.today()
    start_value = None
    if due is not None:
        # A target to reach by a date (weight): the way to go follows where it starts.
        if due <= from_day:
            raise ValueError("The date to reach it by must be after today.")
        from trackers.goals.weight import trend_now

        start_value = trend_now(from_day)
        if start_value is None:
            raise ValueError(f"There is no {m.label.lower()} yet to start from.")
        direction = Goal.Direction.AT_MOST if value < start_value else Goal.Direction.AT_LEAST
    direction = direction or m.direction
    current = goal_on(key, from_day)
    if (
        current is not None
        and current.target == value
        and current.direction == direction
        and current.due == due
    ):
        return current
    rows = Goal.objects.select_for_update().filter(metric=key)
    if not rows.exists() and (first := _default(m)) is not None:
        # The first change: keep the default as what held before, so past days stay as
        # they were.
        first.ends_on = from_day - timedelta(days=1)
        first.save()
    rows.filter(starts_on__gte=from_day).delete()
    rows.filter(Q(starts_on__isnull=True) | Q(starts_on__lt=from_day)).filter(
        Q(ends_on__isnull=True) | Q(ends_on__gte=from_day)
    ).update(ends_on=from_day - timedelta(days=1))
    return Goal.objects.create(
        metric=key,
        target=value,
        direction=direction,
        period=Goal.Period.BY if due else m.period,
        starts_on=from_day,
        due=due,
        start_value=start_value,
    )


def set_rest(day: date, rest: bool = True, note: str = "") -> None:
    """Mark a day as a rest day (not judged, doesn't break streaks), or unmark it."""
    if rest:
        RestDay.objects.update_or_create(day=day, defaults={"note": note})
    else:
        RestDay.objects.filter(day=day).delete()


def stop_goal(key: str, from_day: date | None = None) -> None:
    """End a metric's goal (a weight goal no longer wanted): it held until yesterday.
    A metric with a default goal goes back to the default."""
    from_day = from_day or days.today()
    rows = Goal.objects.filter(metric=key)
    rows.filter(starts_on__gte=from_day).delete()
    rows.filter(Q(ends_on__isnull=True) | Q(ends_on__gte=from_day)).update(
        ends_on=from_day - timedelta(days=1)
    )
    m = metric(key)
    if m is not None and m.default is not None:
        Goal.objects.create(
            metric=key, target=m.default, direction=m.direction, period=m.period, starts_on=from_day
        )

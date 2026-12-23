"""How goals are going (Phase 9, 0.9.2). Plain Python over Tracker.metrics(): no brigit.

Ben's choices (11 Dec): a day is judged only once it is over (until then it is "open"
and just shows progress); daily goals get a weekly tally ("5 of 7 days") beside them;
streaks (current and best) per goal; rest days marked by hand are skipped, neither
missed nor breaking a streak (except metrics with rest_days=False: sleep, water). Week goals
(gym visits) are judged per Monday-to-Sunday week the same way.

States: met, missed, open (today or this week, still going), rest, blank (nothing
logged for a metric whose blank days aren't judged, e.g. sleep), future.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from agent.contract import Attention, Metric
from dagda import days
from trackers.goals import services
from trackers.goals.models import Goal, RestDay

MET, MISSED, OPEN, REST, BLANK, FUTURE = "met", "missed", "open", "rest", "blank", "future"
STREAK_DAYS = 400  # how far back streaks look (a best streak older than this is lost)


@dataclass
class Mark:
    """One day (or week) of one goal."""

    day: date  # the day, or a week's Monday
    value: float | None
    target: float | None
    direction: str
    state: str

    @property
    def percent(self) -> int | None:
        if self.value is None or not self.target:
            return None
        return round(self.value * 100 / self.target)

    @property
    def gap(self) -> float | None:
        """How far from the goal: still to go for "at least", over by for "at most"."""
        if self.value is None or self.target is None:
            return None
        if self.direction == Goal.Direction.AT_MOST:
            return max(self.value - self.target, 0)
        return max(self.target - self.value, 0)


def meets(direction: str, value: float, target: float) -> bool:
    if direction == Goal.Direction.AT_MOST:
        return value <= target
    return value >= target


def _goals_by_day(key: str, m: Metric, first: date, last: date) -> dict[date, Goal | None]:
    """The goal that held on each day (week metrics: on each Monday)."""
    rows = services.history(key)
    default = services.goal_on(key, first) if not rows else None
    out = {}
    d = first
    while d <= last:
        out[d] = next((g for g in rows if g.holds_on(d)), default)
        d += timedelta(weeks=1) if m.period == Metric.WEEK else timedelta(days=1)
    return out


def marks(key: str, first: date, last: date, today: date | None = None) -> list[Mark]:
    """Each day of a metric's goal from first to last (a week goal: each week touching
    them, by Monday)."""
    m = services.metric(key)
    if m is None:
        return []
    today = today or days.today()
    week = m.period == Metric.WEEK
    if week:
        first, last = days.week_start(first), days.week_start(last)
        current = days.week_start(today)
    else:
        current = today
    values = m.values(first, last + timedelta(days=6) if week else last)
    rest = set(
        RestDay.objects.filter(day__range=(first, last + timedelta(days=6))).values_list(
            "day", flat=True
        )
    )
    out = []
    for d, goal in _goals_by_day(key, m, first, last).items():
        value = values.get(d)
        if value is None and m.blank_is_zero and d <= current:
            value = 0
        target = goal.target if goal else None
        direction = goal.direction if goal else m.direction
        if d > current:
            state = FUTURE
        elif goal is None or goal.period == Goal.Period.BY:
            state = BLANK  # a target to reach by a date is judged by weight.outlook
        elif not week and m.rest_days and d in rest:
            state = REST
        elif d == current:
            # Still going: met already only for "at least" (an "at most" can still go over).
            done = value is not None and direction == Goal.Direction.AT_LEAST
            state = MET if done and meets(direction, value, target) else OPEN
        elif value is None:
            state = BLANK
        else:
            state = MET if meets(direction, value, target) else MISSED
        out.append(Mark(d, value, target, direction, state))
    return out


def streaks(key: str, today: date | None = None) -> dict[str, int]:
    """Current and best run of met days (weeks for a week goal). Rest and blank days are
    stepped over; an open today neither adds nor breaks."""
    today = today or days.today()
    m = services.metric(key)
    if m is None:
        return {"current": 0, "best": 0}
    span = timedelta(days=STREAK_DAYS)
    run = best = 0
    for mark in marks(key, today - span, today, today):
        if mark.state == MET:
            run += 1
            best = max(best, run)
        elif mark.state == MISSED:
            run = 0
    return {"current": run, "best": best}


def tally(key: str, week: date, today: date | None = None) -> dict[str, int]:
    """A daily goal over one Monday-to-Sunday week: days met, and days judged (met or
    missed; open, rest and blank days left out)."""
    found = marks(key, days.week_start(week), days.week_start(week) + timedelta(days=6), today)
    return {
        "met": sum(1 for x in found if x.state == MET),
        "judged": sum(1 for x in found if x.state in (MET, MISSED)),
    }


def _fmt(value: float, unit: str) -> str:
    if unit == "h":
        return f"{value:g} h"
    return f"{round(value):,} {unit}"


def attention(today: date | None = None) -> list[Attention]:
    """Goals off track, for the Needs doing list (Phase 13's board): a daily goal
    missed two days running, or a week goal that needs a visit every day left."""
    today = today or days.today()
    items = []
    for key, m in services.metrics().items():
        goal = services.goal_on(key, today)
        if goal is None:
            continue
        if goal.period == Goal.Period.BY:
            from trackers.goals.weight import outlook

            found = outlook(goal, today)
            if found["state"] in ("behind", "overdue"):
                items.append(
                    Attention(
                        f"{m.label}: behind for {goal.target:g} {m.unit} by {goal.due:%d %b}",
                        when=Attention.WEEK,
                        key=f"goals:{key}:{days.week_start(today)}",
                    )
                )
            continue
        if m.period == Metric.WEEK:
            mark = marks(key, today, today, today)[0]
            if mark.state != OPEN or mark.value is None:
                continue
            left = mark.gap or 0
            days_left = 7 - today.weekday()  # today included
            if left and left >= days_left - 1:
                when = Attention.TODAY if left >= days_left else Attention.WEEK
                items.append(
                    Attention(
                        f"{m.label}: {_fmt(left, m.unit)} to go, {days_left} days left",
                        when=when,
                        key=f"goals:{key}:{days.week_start(today)}",
                    )
                )
            continue
        last2 = marks(key, today - timedelta(days=2), today - timedelta(days=1), today)
        if len(last2) == 2 and all(x.state == MISSED for x in last2):
            items.append(
                Attention(
                    f"{m.label}: goal missed two days running",
                    when=Attention.WEEK,
                    key=f"goals:{key}:{today}",
                )
            )
    return items

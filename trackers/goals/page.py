"""The Goals page (/goals/, Phase 9, 0.9.4): every goal with today, this week's days,
the week's tally and streaks; the weight goal with its trend and pace; rest days, the
kcal suggestion and setting a goal in the side third."""

from __future__ import annotations

from datetime import date, timedelta

from agent.contract import Metric
from dagda import days
from trackers.goals import progress, services, weight
from trackers.goals.models import Goal, RestDay

# Groups on the page, in order; a metric in none of them goes last.
GROUPS = [
    ("Food", "fork-knife", ["kcal", "protein", "carbs", "fat", "water"]),
    ("Activity", "sneaker-move", ["steps", "active_min", "kcal_burned", "gym_visits"]),
    ("Body", "person-simple", ["sleep"]),
]
WEEKS_SHOWN = 8  # week goals show this many weeks of lamps
SEGMENTS = 20


def _fmt(value: float | None, m: Metric) -> str:
    if value is None:
        return "–"
    if m.unit == "h":
        return f"{value:g}"
    if value >= 10000:
        return f"{value / 1000:.1f}k"
    return f"{round(value):,}"


def _bar(mark: progress.Mark) -> dict:
    """A segmented bar to 1.25x the goal, the goal tick at 80%; past the goal "at most"
    segments go red, "at least" ones glow (achieved)."""
    share = (mark.value or 0) / mark.target if mark.target else 0
    lit = min(round(share * 16), SEGMENTS)
    over = mark.direction == Goal.Direction.AT_MOST
    return {
        "segs": [
            {"on": i < lit, "past": i >= 16, "bad": over and i >= 16 and i < lit}
            for i in range(SEGMENTS)
        ],
        "share": share,
    }


def goal_row(key: str, m: Metric, today: date) -> dict | None:
    goal = services.goal_on(key, today)
    if goal is None or goal.period == Goal.Period.BY:
        return None
    week = m.period == Metric.WEEK
    if week:
        lamps = progress.marks(key, today - timedelta(weeks=WEEKS_SHOWN - 1), today, today)
        tally = None
    else:
        monday = days.week_start(today)
        lamps = progress.marks(key, monday, monday + timedelta(days=6), today)
        tally = progress.tally(key, monday, today)
    now = lamps[-1] if week else next(x for x in lamps if x.day == today)
    return {
        "key": key,
        "m": m,
        "goal": goal,
        "how": "at most" if goal.direction == Goal.Direction.AT_MOST else "at least",
        "per": "a week" if week else ("a night" if key == "sleep" else "a day"),
        "target": _fmt(goal.target, m),
        "now": now,
        "value": _fmt(now.value, m),
        "bar": _bar(now),
        "lamps": [
            {
                "state": x.state,
                "label": f"wk {x.day.isocalendar()[1]}" if week else x.day.strftime("%a")[:2],
                "title": f"{x.day:%a %d %b}: {_fmt(x.value, m)} {m.unit}",
            }
            for x in lamps
        ],
        "tally": tally,
        "streak": progress.streaks(key, today),
        "since": goal.starts_on,
    }


def groups(today: date) -> list[dict]:
    found = services.metrics()
    out, seen = [], set()
    for title, icon, keys in GROUPS:
        rows = [r for k in keys if k in found and (r := goal_row(k, found[k], today))]
        seen.update(keys)
        if rows:
            out.append({"title": title, "icon": icon, "rows": rows})
    rest = [r for k, m in found.items() if k not in seen and (r := goal_row(k, m, today))]
    if rest:
        out.append({"title": "Other", "icon": "target", "rows": rest})
    return out


def weight_card(today: date) -> dict | None:
    """The weight goal: outlook, the kcal suggestion, and a chart from the goal's start to
    its date: weigh-ins so far, the straight line it needs, and where the pace lately
    leads (all in a 0-100 box)."""
    goal = services.goal_on("weight", today)
    if goal is None or goal.period != Goal.Period.BY:
        return None
    look = weight.outlook(goal, today)
    start = goal.starts_on or today
    span = max((goal.due - start).days, 1)
    rows = weight._rows(start - timedelta(weeks=2), today)
    kgs = [kg for _, kg in rows] + [goal.target, goal.start_value or goal.target]
    lo, hi = min(kgs) - 0.6, max(kgs) + 0.6

    def x(d: date) -> float:
        return round((d - start).days / span * 100, 2)

    def y(kg: float) -> float:
        return round(100 - (kg - lo) / (hi - lo) * 100, 2)

    chart = {
        "dots": [{"x": x(d), "y": y(kg), "kg": kg, "day": d} for d, kg in rows if d >= start],
        "plan": f"0,{y(goal.start_value or goal.target)} 100,{y(goal.target)}",
        "target_y": y(goal.target),
        "today_x": x(today),
    }
    if look.get("rate") is not None and look.get("now") is not None:
        end = look["now"] + look["rate"] * (goal.due - today).days / 7
        chart["pace"] = f"{x(today)},{y(look['now'])} 100,{y(end)}"
    done = round((look.get("percent") or 0) / 5)
    return {
        "goal": goal,
        "look": look,
        "segs": [i < done for i in range(SEGMENTS)],
        "chart": chart,
        "suggest": weight.suggested_kcal(goal, today),
        "kcal_now": services.target("kcal", today),
    }


def rest_days(today: date) -> dict:
    return {
        "today": RestDay.objects.filter(day=today).first(),
        "recent": list(RestDay.objects.filter(day__lte=today)[:5]),
    }


def changes(limit: int = 6) -> list[dict]:
    """The latest goal changes, newest first."""
    found = services.metrics()
    rows = Goal.objects.filter(starts_on__isnull=False).order_by("-starts_on", "-id")[:limit]
    return [{"g": g, "m": found.get(g.metric)} for g in rows]


def settable() -> list[Metric]:
    return list(services.metrics().values())

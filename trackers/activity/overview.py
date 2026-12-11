"""The Activity page: Gym and Out and about together, and whether each day was active.

Top card: a combined 12-week heatmap (Gym + Out and about) on the left; segmented LED rings
on the right (steps outside, time active, calories burned inside) for the focus day with
readouts beside, and a three-bar LED meter per day of the week. Each lap past a goal
shifts the ring's hue. Steps stay empty until they arrive from the watch (Health Connect).
"""

from __future__ import annotations

import colorsys
from datetime import date, timedelta
from math import cos, radians, sin

from django.urls import reverse

from dagda.days import bounds as day_bounds
from dagda.days import day_of, heatmap_first
from journal.models import activity_goals
from trackers.activity import page as out_page
from trackers.activity.calories import annotate
from trackers.activity.models import Activity
from trackers.exercise import page as gym_page
from trackers.exercise.calories import annotate_workout
from trackers.exercise.models import Workout

HEATMAP_WEEKS = 12
WEEK_SIDE = 3
GYM_DEFAULT_MIN = 60  # a gym session with no recorded length
# Radii giving circumferences of 100, 75 and 50 in a 40x40 viewBox.
RING_LABELS = {"steps": "steps", "active": "active min", "kcal": "kcal burned"}


def week_url(start: date) -> str:
    return reverse("activity_overview") + f"?week={start.isoformat()}"


def _range(first: date, last: date):
    lo, hi = day_bounds(first)[0], day_bounds(last)[1]
    return (
        Workout.objects.filter(started_at__gte=lo, started_at__lt=hi),
        Activity.objects.filter(started_at__gte=lo, started_at__lt=hi),
    )


def gym_minutes(w: Workout) -> int:
    return round(w.duration_seconds / 60) if w.duration_seconds else GYM_DEFAULT_MIN


def week_strip(selected: date, today: date) -> list[dict]:
    first = selected - timedelta(weeks=WEEK_SIDE)
    gyms, outs = _range(first, selected + timedelta(weeks=WEEK_SIDE, days=6))
    filled = {
        out_page.week_start(day_of(at))
        for qs in (gyms, outs)
        for at in qs.values_list("started_at", flat=True)
    }
    this_week = out_page.week_start(today)
    out = []
    for i in range(WEEK_SIDE * 2 + 1):
        start = first + timedelta(weeks=i)
        out.append(
            {
                "start": start,
                "end": start + timedelta(days=6),
                "num": start.isocalendar()[1],
                "selected": start == selected,
                "today": start == this_week,
                "filled": start in filled,
                "url": week_url(start),
            }
        )
    return out


def heatmap(today: date, selected: date, keep: date | None = None) -> list[dict]:
    """12 weeks, a column per week, Monday at the top. Each day carries what the
    cells need: gym/out flags, minutes, and the first gym category and
    out-and-about family (a day with both splits on the diagonal)."""
    first = heatmap_first(today, selected, HEATMAP_WEEKS, keep)
    gyms, outs = _range(first, first + timedelta(weeks=HEATMAP_WEEKS, days=-1))
    cats = gym_page.categories()
    info: dict[date, dict] = {}
    for w in gyms.order_by("started_at"):
        d = info.setdefault(day_of(w.started_at), {"gym": [], "out": [], "min": 0})
        d["gym"].append(gym_page.category_of(w, cats)["slot"])
        d["away"] = d.get("away") or not w.at_home  # a session at the gym that day
        d["min"] += gym_minutes(w)
    for a in outs.order_by("started_at"):
        d = info.setdefault(day_of(a.started_at), {"gym": [], "out": [], "min": 0})
        d["out"].append(out_page.family(a.kind))
        d["min"] += a.minutes or 0
    weeks = []
    for c in range(HEATMAP_WEEKS):
        start = first + timedelta(weeks=c)
        cells = []
        for r in range(7):
            d = start + timedelta(days=r)
            i = info.get(d, {"gym": [], "out": [], "min": 0})
            m = i["min"]
            level = 0 if not m else 1 if m < 30 else 2 if m < 60 else 3 if m < 90 else 4
            cells.append(
                {
                    "date": d,
                    "gym": i["gym"][:1],
                    "out": i["out"][:1],
                    "both": bool(i["gym"] and i["out"]),
                    # the day's gym was only at home (Ben, 8 Dec): drawn hollow, and on a
                    # day with an outing too, only the gym half is hollow
                    "home": bool(i["gym"]) and not i.get("away"),
                    "min": m,
                    "level": level,
                    "future": d > today,
                    "today": d == today,
                }
            )
        weeks.append(
            {"start": start, "days": cells, "selected": start == selected, "url": week_url(start)}
        )
    return weeks


SEG_R = {"steps": 43, "active": 33, "kcal": 23}  # LED rings in a 100x100 viewBox
SEG_N = 30


def _arc(r: float, a0: float, a1: float) -> str:
    """An SVG arc path from angle a0 to a1 (degrees, 0 = top, clockwise) around 50,50."""
    x0, y0 = 50 + r * sin(radians(a0)), 50 - r * cos(radians(a0))
    x1, y1 = 50 + r * sin(radians(a1)), 50 - r * cos(radians(a1))
    return f"M{x0:.2f} {y0:.2f}A{r} {r} 0 0 1 {x1:.2f} {y1:.2f}"


RING_BASE = {"steps": "#8fd0ff", "active": "#ffb340", "kcal": "#ff3b2f"}
LAP_SHIFT = {"steps": 55, "active": 35, "kcal": -45}  # degrees of hue per extra lap


def lap_colour(key: str, lap: int) -> str:
    """The ring's colour on a given lap: each lap past the goal turns the hue again."""
    h = RING_BASE[key].lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))
    hue, light, sat = colorsys.rgb_to_hls(r, g, b)
    hue = (hue + LAP_SHIFT[key] * lap / 360) % 1
    r, g, b = colorsys.hls_to_rgb(hue, light, sat)
    return "#" + "".join(f"{round(c * 255):02x}" for c in (r, g, b))


def _segs(key: str, share: float, n: int = SEG_N, gap: float = 1.5) -> list[dict]:
    """`n` LED segments round a full ring from the top, clockwise, lit up to `share`
    of the goal; segments on a lap past the goal carry that lap's colour."""
    step = 360 / n
    start = 0
    lit = round(min(share, 1) * n)
    # Past the goal the ring goes round again in a shifted hue, and again on a third lap
    # (Ben, 5 Dec). lv 0 = first lap, 1 = second, 2 = third and beyond.
    full = int(share)
    part = round((share - full) * n)
    return [
        {
            "d": _arc(SEG_R[key], start + i * step + gap, start + (i + 1) * step - gap),
            "on": i < lit,
            "lv": max(full if i < part else full - 1, 0),
            "lc": lap_colour(key, max(full if i < part else full - 1, 0)),
        }
        for i in range(n)
    ]


def _ring(key: str, value: int | None, goal: int) -> dict:
    raw = (value or 0) / goal
    lit = round(min(raw, 1.25) * 16)  # 16 LEDs reach the goal, 4 more past it
    return {
        "key": key,
        "label": RING_LABELS[key],
        "value": value,
        "goal": goal,
        "goal_label": out_page._short(goal) if key == "steps" else str(goal),
        "pc": round(raw * 100),
        "lv": max(int(raw) - (0 if raw % 1 else 1), 0) if raw >= 1 else 0,
        "lc": lap_colour(key, max(int(raw) - (0 if raw % 1 else 1), 0)),
        "segs": _segs(key, raw),
        "leds": [{"on": i < lit, "over": i >= 16} for i in range(20)],
        "full": raw >= 1,
        "empty": not value,
    }


def day_rings(selected: date, today: date, weight: float | None) -> list[dict]:
    """A week of days, each with its steps / active / kcal values and LED rings. Steps
    are None on days with no total (typed or from the phone). Goals come from Settings
    (activity_goals)."""
    from trackers.steps.services import per_day

    steps = per_day(selected, selected + timedelta(days=6))
    gyms, outs = _range(selected, selected + timedelta(days=6))
    gyms = list(gyms.prefetch_related("exercises__exercise", "exercises__sets", "watch_sessions"))
    outs = annotate(list(outs), weight)
    for w in gyms:
        annotate_workout(w, weight)
    days = []
    for i in range(7):
        d = selected + timedelta(days=i)
        g = [w for w in gyms if day_of(w.started_at) == d]
        o = [a for a in outs if day_of(a.started_at) == d]
        gym_min = sum(gym_minutes(w) for w in g)
        out_min = sum(a.minutes or 0 for a in o)
        kcal = round(sum(w.kcal or 0 for w in g) + sum(a.kcal or 0 for a in o)) if weight else None
        vals = {"steps": steps.get(d), "active": gym_min + out_min, "kcal": kcal}
        goals = activity_goals(day=d)  # goals are dated: each day has the one it had
        days.append(
            {
                "day": d,
                "vals": vals,
                "gym_min": gym_min,
                "out_min": out_min,
                "rings": [_ring(k, vals[k], goals[k]) for k in ("steps", "active", "kcal")],
                "today": d == today,
                "future": d > today,
                "closed": vals["active"] >= goals["active"],
            }
        )
    return days


def week_split(rings: list[dict], selected: date | None = None) -> dict:
    gym = sum(d["gym_min"] for d in rings)
    out = sum(d["out_min"] for d in rings)
    total = gym + out
    parts: dict[str, dict] = {}
    per_day: list[dict[str, int]] = [{} for _ in range(7)]
    if selected is not None:
        gyms, outs = _range(selected, selected + timedelta(days=6))
        cats = gym_page.categories()
        entries = [
            (
                "cat-" + (c := gym_page.category_of(w, cats))["slot"],
                c["label"],
                "gym",
                w.started_at,
                gym_minutes(w),
            )
            for w in gyms
        ] + [
            (
                "fam-" + (f := out_page.family(a.kind)),
                out_page.LABELS.get(f, f),
                "out",
                a.started_at,
                a.minutes or 0,
            )
            for a in outs
        ]
        for cls, label, side, at, m in entries:
            p = parts.setdefault(cls, {"cls": cls, "label": label, "side": side, "min": 0})
            p["min"] += m
            i = (day_of(at) - selected).days
            per_day[i][cls] = per_day[i].get(cls, 0) + m
    order = sorted(parts.values(), key=lambda p: (p["side"] != "gym", -p["min"]))
    for p in order:
        p["pc"] = round(p["min"] / total * 100) if total else 0
    # The active-minutes goal gets a dashed line (Ben, 7 Dec), so the scale always has room for it.
    goal = activity_goals()["active"]
    peak = max([sum(d.values()) for d in per_day] + [60, round(goal * 1.15)])
    days = []
    for i, d in enumerate(rings):
        stack = [
            {"cls": p["cls"], "pc": round(per_day[i][p["cls"]] / peak * 100)}
            for p in order
            if per_day[i].get(p["cls"])
        ]
        days.append(
            {
                "day": d["day"],
                "min": sum(per_day[i].values()),
                "stack": stack,
                "mins": [
                    {"cls": p["cls"], "min": per_day[i][p["cls"]]}
                    for p in order
                    if per_day[i].get(p["cls"])
                ],
                "closed": d["closed"],
                "today": d["today"],
                "future": d["future"],
            }
        )
    return {
        "parts": order,
        "gym_parts": [p for p in order if p["side"] == "gym"],
        "out_parts": [p for p in order if p["side"] == "out"],
        "days": days,
        "goal": goal,
        "goal_pc": round(goal / peak * 100) if goal else None,
        "gym": gym,
        "out": out,
        "total": total,
        "gym_pc": round(gym / total * 100) if total else 0,
        "active_days": sum(1 for d in rings if d["closed"]),
    }


BAR_SPAN = 1.5  # the daily bars' track runs to 1.5x the goal, so the goal line sits at 2/3


def _bar(key: str, value: int | None, goal: int) -> dict:
    """One sideways bar: its share of the track (capped), and the part past the goal in
    that metric's second-lap colour, like the rings."""
    share = (value or 0) / goal if goal else 0
    return {
        "key": key,
        "value": value,
        "label": f"{value / 1000:.1f}k" if key == "steps" and value else value,
        "pc": round(min(share, BAR_SPAN) / BAR_SPAN * 100, 1),
        "over": share >= 1,
        "capped": share > BAR_SPAN,
        "lc": lap_colour(key, 1),
    }


def day_bars(rings: list[dict], split: dict) -> dict:
    """The side card's daily bars (Ben, 7 Dec): per day, three sideways bars - steps,
    the activity breakdown (a segment per gym split / out-and-about kind, in its own
    colour) and calories burned - each against its own goal, all goals on one line."""
    goals = activity_goals()
    track = {k: goals[k] * BAR_SPAN for k in ("steps", "active", "kcal")}
    days = []
    for ring_day, split_day in zip(rings, split["days"], strict=True):
        v = ring_day["vals"]
        active = _bar("active", v["active"], goals["active"])
        active["parts"] = [
            {"cls": m["cls"], "pc": round(m["min"] / track["active"] * 100, 1)}
            for m in split_day["mins"]
        ]
        # Trim the segments to the track when the day runs past 1.5x the goal.
        room = 100.0
        for part in active["parts"]:
            part["pc"] = min(part["pc"], room)
            room -= part["pc"]
        days.append(
            {
                "day": ring_day["day"],
                "today": ring_day["today"],
                "future": ring_day["future"],
                "bars": [
                    _bar("steps", v["steps"], goals["steps"]),
                    active,
                    _bar("kcal", v["kcal"], goals["kcal"]),
                ],
            }
        )
    # Three stat windows over the bars (Ben, 7 Dec): the week's average steps (days with a
    # count only) and how the active minutes split between the gym and out and about.
    known = [d["vals"]["steps"] for d in rings if d["vals"]["steps"] is not None]
    total = split["gym"] + split["out"]
    return {
        "days": days,
        "goal_frac": round(1 / BAR_SPAN, 4),
        "avg_steps": round(sum(known) / len(known)) if known else None,
        "gym_pc": round(split["gym"] / total * 100) if total else None,
        "out_pc": 100 - round(split["gym"] / total * 100) if total else None,
    }


def week_items(selected: date, weight: float | None) -> list:
    """The week's gym sessions and activities together, newest first, each dressed for
    its own card template (`is_gym` tells them apart)."""
    workouts = gym_page.week_workouts(selected, weight, gym_page.categories())
    for w in workouts:
        w.is_gym = True
    acts = out_page.week_activities(selected, weight)
    for a in acts:
        a.is_gym = False
    return sorted([*workouts, *acts], key=lambda x: x.started_at, reverse=True)

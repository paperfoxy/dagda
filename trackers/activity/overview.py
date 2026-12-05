"""The Activity page: Gym and Out and about together, and whether each day was active.

Top card: a combined 12-week heatmap (Gym + Out and about) on the left; daily rings on
the right (steps outside, time active, calories burned inside), today's big with
seven-seg readouts, and a small ring per day of the week. Steps stay empty until they
arrive from the watch (Health Connect).
"""

from __future__ import annotations

from datetime import date, timedelta
from math import pi

from django.urls import reverse

from dagda.days import bounds as day_bounds
from dagda.days import day_of
from dagda.segments import dashes, seven_seg
from trackers.activity import page as out_page
from trackers.activity.calories import annotate
from trackers.activity.models import Activity
from trackers.exercise import page as gym_page
from trackers.exercise.calories import annotate_workout
from trackers.exercise.models import Workout

HEATMAP_WEEKS = 12
WEEK_SIDE = 3
GYM_DEFAULT_MIN = 60  # a gym session with no recorded length
RING_GOALS = {"steps": 10000, "active": 30, "kcal": 500}
# Radii giving circumferences of 100, 75 and 50 in a 40x40 viewBox.
RING_R = {"steps": 15.9155, "active": 11.9366, "kcal": 7.9577}
RING_LABELS = {"steps": "steps", "active": "active min", "kcal": "kcal burned"}
RING_WIDTH = {"steps": 5, "active": 3, "kcal": 3}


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


def heatmap(today: date, selected: date) -> list[dict]:
    """12 weeks, a column per week, Monday at the top. Each day carries what the
    three mock colourings need: gym/out flags, minutes, and the first gym category
    and out-and-about family."""
    first = out_page.week_start(today) - timedelta(weeks=HEATMAP_WEEKS - 1)
    gyms, outs = _range(first, out_page.week_start(today) + timedelta(days=6))
    cats = gym_page.categories()
    info: dict[date, dict] = {}
    for w in gyms.order_by("started_at"):
        d = info.setdefault(day_of(w.started_at), {"gym": [], "out": [], "min": 0})
        d["gym"].append(gym_page.category_of(w, cats)["slot"])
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


from math import cos, radians, sin

SEG_R = {"steps": 43, "active": 33, "kcal": 23}  # LED rings in a 100x100 viewBox
SEG_N = 30


def _arc(r: float, a0: float, a1: float) -> str:
    """An SVG arc path from angle a0 to a1 (degrees, 0 = top, clockwise) around 50,50."""
    x0, y0 = 50 + r * sin(radians(a0)), 50 - r * cos(radians(a0))
    x1, y1 = 50 + r * sin(radians(a1)), 50 - r * cos(radians(a1))
    return f"M{x0:.2f} {y0:.2f}A{r} {r} 0 0 1 {x1:.2f} {y1:.2f}"


import colorsys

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


def _segs(key: str, share: float, n: int = SEG_N, gap: float = 1.5, sweep: float = 360) -> list[dict]:
    """`n` LED segments round a ring, lit up to `share` of the goal. A sweep under 360
    leaves a gap at the bottom (the ring starts bottom-left and runs clockwise)."""
    step = sweep / n
    start = 0 if sweep >= 360 else 180 + (360 - sweep) / 2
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


def _ring(key: str, value: int | None) -> dict:
    r = RING_R[key]
    circ = 2 * pi * r
    share = min((value or 0) / RING_GOALS[key], 1)
    dash = round(circ * share, 2)
    raw = (value or 0) / RING_GOALS[key]
    lit = round(min(raw, 1.25) * 16)  # 16 LEDs reach the goal, 4 more past it
    return {
        "key": key,
        "label": RING_LABELS[key],
        "value": value,
        "pc": round(raw * 100),
        "lv": max(int(raw) - (0 if raw % 1 else 1), 0) if raw >= 1 else 0,
        "lc": lap_colour(key, max(int(raw) - (0 if raw % 1 else 1), 0)),
        "angle": round(-50 + min(raw, 1.2) * 100 / 1.2 * 1.0, 1),  # VU needle, -50..+50 deg
        "segs": _segs(key, raw),
        "segs16": _segs(key, raw, 16, 3),
        "arc270": _segs(key, raw, 24, 1.2, 270),
        "leds": [{"on": i < lit, "over": i >= 16} for i in range(20)],
        "r": r,
        "dash": dash,
        "gap": round(circ - dash + 0.01, 2),
        "offset": round(circ / 4, 2),
        "full": share >= 1,
        "empty": not value,
    }


def mock_steps(d: date, active_min: int) -> int:
    """MOCK: made-up steps for screenshots until Health Connect sends real ones."""
    return 4200 + (d.toordinal() * 7919) % 6500 + active_min * 60


def day_rings(selected: date, today: date, weight: float | None, fake_steps: bool = False) -> list[dict]:
    gyms, outs = _range(selected, selected + timedelta(days=6))
    gyms = list(gyms.prefetch_related("exercises__exercise", "exercises__sets"))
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
        kcal = (
            round(sum(w.kcal or 0 for w in g) + sum(a.kcal or 0 for a in o)) if weight else None
        )
        steps = mock_steps(d, gym_min + out_min) if fake_steps and d <= today else None
        vals = {"steps": steps, "active": gym_min + out_min, "kcal": kcal}
        days.append(
            {
                "day": d,
                "vals": vals,
                "gym_min": gym_min,
                "out_min": out_min,
                "rings": [_ring(k, vals[k]) for k in ("steps", "active", "kcal")],
                "today": d == today,
                "future": d > today,
                "closed": vals["active"] >= RING_GOALS["active"],
            }
        )
    return days


def readout(day: dict) -> list[dict]:
    v = day["vals"]
    out = []
    for key, width in (("steps", 5), ("active", 3), ("kcal", 4)):
        n = v[key]
        out.append(
            {
                "key": key,
                "label": RING_LABELS[key],
                "goal": f"{RING_GOALS[key]:,}",
                "digits": dashes(width) if n is None else seven_seg(min(n, 10**width - 1), width),
            }
        )
    return out


def week_split(rings: list[dict]) -> dict:
    gym = sum(d["gym_min"] for d in rings)
    out = sum(d["out_min"] for d in rings)
    total = gym + out
    return {
        "gym": gym,
        "out": out,
        "total": total,
        "gym_pc": round(gym / total * 100) if total else 0,
        "active_days": sum(1 for d in rings if d["closed"]),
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

"""The Body page (/body/): weight and body composition, sleep and water for a week.

MOCK (6 Dec): ?v=a weight trend line + sleep timeline | ?v=b composition columns + sleep
hours columns. Not final; Ben picks one.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from django.utils import timezone

from dagda import days
from journal.models import Profile
from trackers.sleep.models import Night
from trackers.water.models import Drink
from trackers.weight.models import WeighIn

TREND_WEEKS = 12
SLEEP_FROM_H = 20  # the sleep timeline runs 20:00 to 12:00
SLEEP_SPAN_H = 16


def _profile() -> Profile | None:
    return Profile.objects.order_by("-updated_at").first()


def _mini(rows, first, span_days, get) -> dict | None:
    """A small 12-week trend for one composition figure: line points, the latest value,
    and its change since the first weigh-in in the window."""
    got = [(r, get(r)) for r in rows if get(r) is not None]
    if len(got) < 2:
        return None
    vals = [v for _, v in got]
    lo, hi = min(vals) - 0.3, max(vals) + 0.3
    pts = []
    for r, v in got:
        x = (r.day - first).days / span_days * 100
        pts.append(f"{round(x, 2)},{round(100 - (v - lo) / (hi - lo) * 100, 2)}")
    return {
        "points": " ".join(pts),
        "now": vals[-1],
        "change": round(vals[-1] - vals[0], 1),
        "hi": round(max(vals), 1),
        "lo": round(min(vals), 1),
    }


def weight(today: date) -> dict:
    """Weigh-ins over 12 weeks as chart points (0-100 boxes), the latest one, and the
    change over 4 and 12 weeks."""
    first = today - timedelta(weeks=TREND_WEEKS)
    lo = days.bounds(first)[0]
    rows = list(WeighIn.objects.filter(measured_at__gte=lo).order_by("measured_at"))
    latest = WeighIn.objects.order_by("-measured_at").first()
    out = {"latest": latest, "rows": rows, "points": "", "trend": "", "dots": []}
    if not rows:
        return out
    profile = _profile()
    out["bmi"] = latest.bmi(profile.height_cm if profile else None)
    kgs = [r.weight_kg for r in rows]
    lo_kg, hi_kg = min(kgs) - 0.8, max(kgs) + 0.8
    span_days = TREND_WEEKS * 7

    def xy(r, kg):
        x = (r.day - first).days / span_days * 100
        y = 100 - (kg - lo_kg) / (hi_kg - lo_kg) * 100
        return round(x, 2), round(y, 2)

    pts = [xy(r, r.weight_kg) for r in rows]
    out["points"] = " ".join(f"{x},{y}" for x, y in pts)
    out["dots"] = [{"x": x, "y": y, "kg": r.weight_kg, "day": r.day} for (x, y), r in zip(pts, rows)]
    # Trend: average of the weigh-ins in the 3 weeks up to each one.
    trend = []
    for r in rows:
        near = [o.weight_kg for o in rows if timedelta(0) <= r.day - o.day <= timedelta(days=20)]
        trend.append(xy(r, sum(near) / len(near)))
    out["trend"] = " ".join(f"{x},{y}" for x, y in trend)
    out["scale"] = [
        {"kg": round(hi_kg - (hi_kg - lo_kg) * i / 4, 1), "y": i * 25} for i in range(5)
    ]
    out["months"] = []
    d = first.replace(day=1)
    while d <= today:
        if d >= first:
            out["months"].append({"label": d.strftime("%b"), "x": round((d - first).days / span_days * 100, 2)})
        d = (d + timedelta(days=32)).replace(day=1)

    def change(weeks):
        old = [r for r in rows if r.day <= today - timedelta(weeks=weeks)]
        if not old:
            return None
        return round(latest.weight_kg - old[-1].weight_kg, 1)

    out["fat"] = _mini(rows, first, span_days, lambda r: r.fat_kg)
    out["muscle"] = _mini(rows, first, span_days, lambda r: r.muscle_kg)
    out["d4"], out["d12"] = change(4), change(12) if len(rows) > 1 else None
    if out["d12"] is None and len(rows) > 1:
        out["d12"] = round(latest.weight_kg - rows[0].weight_kg, 1)
    # Composition columns (option B): the rest at the bottom (cut off below the lightest,
    # so changes show), then muscle, then fat on top.
    rests = [r.weight_kg - (r.fat_kg or 0) - (r.muscle_kg or 0) for r in rows]
    base = min(rests) - 2
    top = max(kgs) - base
    out["cols"] = [
        {
            "day": r.day,
            "kg": r.weight_kg,
            "fat": round((r.fat_kg or 0) / top * 100, 1),
            "muscle": round((r.muscle_kg or 0) / top * 100, 1),
            "rest": round((rest - base) / top * 100, 1),
            "x": round((r.day - first).days / span_days * 100, 2),
        }
        for r, rest in zip(rows, rests)
    ]
    return out


def sleep(week: date, today: date, goal_h: float) -> dict:
    lo, hi = days.bounds(week)[0], days.bounds(week + timedelta(days=6))[1]
    nights = {n.day: n for n in Night.objects.filter(woke_at__gte=lo, woke_at__lt=hi)}
    rows = []
    for i in range(7):
        d = week + timedelta(days=i)
        n = nights.get(d)
        row = {"day": d, "night": n, "today": d == today, "future": d > today}
        if n:
            base = timezone.localtime(n.asleep_at)
            ref = datetime.combine(
                (base - timedelta(hours=12)).date(), time(SLEEP_FROM_H), tzinfo=base.tzinfo
            )
            start_h = (base - ref).total_seconds() / 3600
            row.update(
                left=round(max(start_h, 0) / SLEEP_SPAN_H * 100, 2),
                width=round(n.minutes / 60 / SLEEP_SPAN_H * 100, 2),
                asleep=base,
                woke=timezone.localtime(n.woke_at),
                hours=n.hours,
                hit=n.hours >= goal_h,
                pc=round(min(n.hours / 12, 1) * 100, 1),
            )
        rows.append(row)
    got = [r["hours"] for r in rows if r["night"]]
    last = Night.objects.order_by("-woke_at").first()
    return {
        "rows": rows,
        "avg": round(sum(got) / len(got), 1) if got else None,
        "count": len(got),
        "goal": goal_h,
        "goal_x": round(goal_h / 12 * 100, 1),
        "ticks": [
            {"x": round(h / SLEEP_SPAN_H * 100, 2), "label": f"{(SLEEP_FROM_H + h) % 24:02d}"}
            for h in range(0, SLEEP_SPAN_H + 1, 4)
        ],
        "last": last,
    }


def water(week: date, today: date, goal: int) -> dict:
    lo, hi = days.bounds(week)[0], days.bounds(week + timedelta(days=6))[1]
    totals: dict[date, int] = {}
    for d in Drink.objects.filter(drunk_at__gte=lo, drunk_at__lt=hi):
        totals[d.day] = totals.get(d.day, 0) + d.ml * (d.count or 1)
    top = max([goal * 1.3, *totals.values()])
    rows = []
    for i in range(7):
        d = week + timedelta(days=i)
        ml = totals.get(d)
        rows.append(
            {
                "day": d,
                "ml": ml,
                "pc": round((ml or 0) / top * 100, 1),
                "hit": (ml or 0) >= goal,
                "today": d == today,
                "future": d > today,
            }
        )
    got = [r["ml"] for r in rows if r["ml"]]
    return {
        "rows": rows,
        "goal": goal,
        "goal_pc": round(goal / top * 100, 1),
        "avg": round(sum(got) / len(got)) if got else None,
        "hit": sum(1 for r in rows if r["hit"]),
    }

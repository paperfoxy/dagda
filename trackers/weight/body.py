"""The Body page (/body/, Ben picked A on 6 Dec): weight and body composition, sleep,
water and steps for a week.

Main two-thirds: a 12-week weight chart (every weigh-in, with a trend line through the
3 weeks up to each one), the latest weight with its change over 4 and 12 weeks, and a
row of body-composition readouts from the latest weigh-in. Then the week's nights on a
20:00 to 12:00 timeline, then water and steps side by side. Side third: last night, and
12-week trends for fat and muscle.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta

from django.utils import timezone

from dagda import days
from journal.models import Profile
from trackers.sleep import services as sleep_services
from trackers.sleep.models import Night
from trackers.water.models import Drink
from trackers.weight.models import WeighIn

TREND_WEEKS = 12
TREND_DAYS = 20  # the trend line averages the weigh-ins in the 3 weeks up to each
# Each day's sleep row runs 18:00 the evening before to 18:00 (Ben, 7 Dec): the night's
# pieces, then afternoon naps at the right-hand end.
SLEEP_FROM_H = 18
SLEEP_SPAN_H = 24


def profile() -> Profile | None:
    return Profile.objects.order_by("-updated_at").first()


def _x(day: date, first: date) -> float:
    return round((day - first).days / (TREND_WEEKS * 7) * 100, 2)


def _y(value: float, lo: float, hi: float) -> float:
    return round(100 - (value - lo) / (hi - lo) * 100, 2)


def _line(pts: list[tuple[float, float]]) -> str:
    return " ".join(f"{x},{y}" for x, y in pts)


def trend(rows: list[WeighIn], first: date, get: Callable[[WeighIn], float | None]) -> dict | None:
    """A small 12-week line for one body-composition figure, its latest value and the
    change since the first weigh-in in the window. None with fewer than two readings."""
    got = [(r, get(r)) for r in rows if get(r) is not None]
    if len(got) < 2:
        return None
    vals = [v for _, v in got]
    lo, hi = min(vals) - 0.3, max(vals) + 0.3
    return {
        "points": _line([(_x(r.day, first), _y(v, lo, hi)) for r, v in got]),
        "now": vals[-1],
        "change": round(vals[-1] - vals[0], 1),
        "hi": round(max(vals), 1),
        "lo": round(min(vals), 1),
    }


def weight(today: date, height_cm: float | None, target: float | None = None) -> dict:
    """Weigh-ins over the last 12 weeks as chart points (in a 0-100 box), the latest
    weigh-in, its change over 4 and 12 weeks, and the fat and muscle trends."""
    first = today - timedelta(weeks=TREND_WEEKS)
    rows = list(
        WeighIn.objects.filter(measured_at__gte=days.bounds(first)[0]).order_by("measured_at")
    )
    latest = WeighIn.objects.order_by("-measured_at").first()
    out: dict = {"latest": latest, "count": len(rows), "fat": None, "muscle": None}
    out["bmi"] = latest.bmi(height_cm) if latest else None
    if not rows:
        return out
    kgs = [r.weight_kg for r in rows] + ([target] if target is not None else [])
    lo, hi = min(kgs) - 0.8, max(kgs) + 0.8
    if target is not None:  # the weight goal's line (Phase 9)
        out["target_y"] = _y(target, lo, hi)
    out["dots"] = [
        {"x": _x(r.day, first), "y": _y(r.weight_kg, lo, hi), "kg": r.weight_kg, "day": r.day}
        for r in rows
    ]
    out["points"] = _line([(d["x"], d["y"]) for d in out["dots"]])
    smooth = []
    for r in rows:
        near = [o.weight_kg for o in rows if timedelta(0) <= r.day - o.day <= timedelta(TREND_DAYS)]
        smooth.append((_x(r.day, first), _y(sum(near) / len(near), lo, hi)))
    out["trend"] = _line(smooth)
    out["scale"] = [{"kg": round(hi - (hi - lo) * i / 4, 1), "y": i * 25} for i in range(1, 4)]
    months, d = [], (first.replace(day=1) + timedelta(days=32)).replace(day=1)
    while d <= today:
        months.append({"label": d.strftime("%b"), "x": _x(d, first)})
        d = (d + timedelta(days=32)).replace(day=1)
    out["months"] = months

    def change(weeks: int) -> float | None:
        old = [r for r in rows if r.day <= today - timedelta(weeks=weeks)] or rows[:1]
        if old[-1] is rows[-1]:
            return None
        return round(latest.weight_kg - old[-1].weight_kg, 1)

    out["d4"], out["d12"] = change(4), change(TREND_WEEKS)
    out["fat"] = trend(rows, first, lambda r: r.fat_kg)
    out["muscle"] = trend(rows, first, lambda r: r.muscle_kg)
    return out


def _span(n: Night, start: datetime) -> dict:
    """One sleep's place on a row's timeline, in % of the row."""
    asleep, woke = timezone.localtime(n.asleep_at), timezone.localtime(n.woke_at)
    from_h = (asleep - start).total_seconds() / 3600
    left = min(max(from_h, 0), SLEEP_SPAN_H)
    right = min(max(from_h + n.in_bed_minutes / 60, 0), SLEEP_SPAN_H)
    return {
        "left": round(left / SLEEP_SPAN_H * 100, 2),
        "width": round((right - left) / SLEEP_SPAN_H * 100, 2),
        "asleep": asleep,
        "woke": woke,
    }


def sleep(week: date, today: date, goal_h: float) -> dict:
    """The week's sleep on an 18:00 to 18:00 timeline, a row per day (Ben, 7 Dec): the
    night's pieces from the evening before, then any afternoon nap on the same row."""
    days_sleep = sleep_services.between(week, week + timedelta(days=6))
    rows = []
    for i in range(7):
        d = week + timedelta(days=i)
        s = days_sleep.get(d)
        night = s if s and s.pieces else None
        row = {"day": d, "night": night, "today": d == today, "future": d > today}
        if s:
            # The row starts at 18:00 the evening before the day.
            start = datetime.combine(
                d - timedelta(days=1), time(SLEEP_FROM_H), timezone.get_current_timezone()
            )
            row["bars"] = [_span(n, start) for n in s.pieces]
            row["naps"] = [_span(n, start) for n in s.naps]
            row["nap_length"] = s.nap_length if s.naps else ""
        if night:
            row.update(
                asleep=timezone.localtime(night.asleep_at),
                woke=timezone.localtime(night.woke_at),
                hours=night.hours,
                hit=night.hours >= goal_h,
            )
        rows.append(row)
    got = [r["hours"] for r in rows if r["night"]]
    return {
        "rows": rows,
        "avg": round(sum(got) / len(got), 1) if got else None,
        "count": len(got),
        "goal": goal_h,
        "ticks": [
            {"x": round(h / SLEEP_SPAN_H * 100, 2), "label": f"{(SLEEP_FROM_H + h) % 24:02d}"}
            for h in range(0, SLEEP_SPAN_H + 1, 4)
        ],
        "last": latest_night(),
    }


def latest_night():
    """The newest night (all its pieces added up), as sleep.services.on gives it."""
    for n in Night.objects.order_by("-woke_at")[:20]:
        if not n.is_nap:
            return sleep_services.on(n.day)
    return None


def water(week: date, today: date, goal: int) -> dict:
    """Water (and tea) per day of the week against the goal."""
    lo, hi = days.bounds(week)[0], days.bounds(week + timedelta(days=6))[1]
    totals: dict[date, int] = {}
    for d in Drink.objects.filter(drunk_at__gte=lo, drunk_at__lt=hi):
        totals[d.day] = totals.get(d.day, 0) + d.ml  # ml already counts "2 glasses"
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

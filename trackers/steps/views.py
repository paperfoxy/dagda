"""The steps day page (Ben, 6 Dec): an hourly breakdown, opened from the Steps panels.
Ben picked the running total climbing to the goal line, with time lines and hourly bars
underneath."""

from __future__ import annotations

from datetime import date, timedelta

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from dagda import days
from dagda.days import day_start
from journal.models import activity_goals
from trackers.steps import services
from trackers.steps.models import StepDay

STRIP_SIDE = 3
ACTIVE_HOUR = 250  # an hour with this many steps counts as on your feet


def _url(d: date) -> str:
    return reverse("steps:day", args=[d.isoformat()])


def _strip(selected: date, today: date) -> list[dict]:
    first = selected - timedelta(days=STRIP_SIDE)
    counts = services.per_day(first, selected + timedelta(days=STRIP_SIDE))
    return [
        {
            "date": d,
            "url": _url(d),
            "today": d == today,
            "selected": d == selected,
            "filled": d in counts,
        }
        for d in (first + timedelta(days=i) for i in range(STRIP_SIDE * 2 + 1))
    ]


def _hours(day: date, hours: list[int], goal: int, now) -> dict:
    """The climbing line, its time lines and the hourly bars for one day."""
    start = timezone.localtime(day_start(day))
    peak = max(max(hours), 1)
    bars, climb, running, passed = [], [(0, 0)], 0, None
    top = max(sum(hours), goal) * 1.08
    for i, n in enumerate(hours):
        at = start + timedelta(hours=i)
        future = at > now
        before = running
        running += n
        if passed is None and running >= goal > before and n:
            frac = (goal - before) / n
            passed = at + timedelta(minutes=round(60 * frac))
        bars.append(
            {
                "n": n,
                "pc": round(n / peak * 100),
                "label": f"{at:%H}" if i % 3 == 0 else "",
                "hour": f"{at:%H}:00",
                "future": future,
                "busiest": n == peak and n > 0,
            }
        )
        if not future:
            climb.append(((i + 1) / 24 * 100, running / top * 100))
    points = " ".join(f"{x:.2f},{100 - y:.2f}" for x, y in climb)
    return {
        "bars": bars,
        "ticks": [{"x": round(i / 24 * 100, 3), "major": i % 3 == 0} for i in range(1, 24)],
        "points": points,
        "area": f"0,100 {points} {climb[-1][0]:.2f},100",
        "goal_y": round(100 - goal / top * 100, 2),
        "end": {"x": climb[-1][0], "y": 100 - climb[-1][1]},
        "passed": passed,
        "passed_x": ((passed - start).total_seconds() / 864) if passed else None,
        "busiest": max(range(24), key=lambda i: hours[i]),
        "active": sum(1 for n in hours if n >= ACTIVE_HOUR),
    }


def _parse(day: str, today: date, latest: date) -> date:
    try:
        selected = date.fromisoformat(day) if day else today
    except ValueError as exc:
        raise Http404("Not a day") from exc
    if not (date(2000, 1, 1) <= selected <= latest):
        raise Http404("Out of range")
    return selected


MAX_STEPS = 200_000


@require_POST
def set_day(request, day: str):
    """Set the day's total by hand, or clear it (Ben, 11 Dec). It counts from now: the
    phone's steps after this go on top for the rest of the day."""
    today = days.today()
    selected = _parse(day, today, today)
    if "clear" in request.POST:
        if services.clear_by_hand(selected):
            messages.success(request, f"Steps for {selected:%a %d %b} are back to the phone's.")
        return redirect(_url(selected))
    raw = request.POST.get("count", "").replace(",", "").strip()
    try:
        count = int(raw)
    except ValueError:
        count = -1
    if not 0 <= count <= MAX_STEPS:
        messages.error(request, "Type the day's steps as a whole number.")
        return redirect(_url(selected))
    services.set_by_hand(selected, count, request.user)
    messages.success(request, f"Steps for {selected:%a %d %b} set to {count:,}.")
    return redirect(_url(selected))


@require_GET
def day(request, day: str = ""):
    today = days.today()
    selected = _parse(day, today, today + timedelta(days=366))
    goal = activity_goals(day=selected)["steps"]
    total = services.on(selected)
    info = services.shown(selected, selected).get(selected)
    override = None
    if info and info["row"].source == StepDay.Source.SET:
        override = {
            "row": info["row"],
            "phone": info["phone"],
            "added": info["added"],
            "adding": bool(info["row"].set_at) and info["row"].set_at < days.bounds(selected)[1],
            "settling": info["row"].phone_seen_at is not None,
        }
    hours = services.hourly(selected)
    chart = _hours(selected, hours, goal, timezone.localtime()) if hours else None
    week_first = selected - timedelta(days=selected.weekday())
    counts = services.per_day(week_first, week_first + timedelta(days=6))
    week_peak = max([goal, *counts.values()])
    week = [
        {
            "date": d,
            "url": _url(d),
            "n": counts.get(d),
            "pc": round((counts.get(d) or 0) / week_peak * 100),
            "hit": (counts.get(d) or 0) >= goal,
            "selected": d == selected,
            "future": d > today,
        }
        for d in (week_first + timedelta(days=i) for i in range(7))
    ]
    busiest = None
    if chart:
        start = timezone.localtime(day_start(selected)) + timedelta(hours=chart["busiest"])
        busiest = {"at": start, "n": hours[chart["busiest"]]}
    return render(
        request,
        "steps/day.html",
        {
            "selected": selected,
            "is_today": selected == today,
            "strip": _strip(selected, today),
            "prev_url": _url(selected - timedelta(days=1)),
            "next_url": _url(selected + timedelta(days=1)),
            "goal": goal,
            "goal_k": f"{goal / 1000:g}k",
            "total": total,
            "from_phone": bool(info and info["phone"] is not None),
            "override": override,
            "can_set": selected <= today,
            "set_url": reverse("steps:set", args=[selected.isoformat()]),
            "pc": round((total or 0) / goal * 100) if goal else 0,
            "chart": chart,
            "busiest": busiest,
            "week": week,
            "week_avg": round(sum(counts.values()) / len(counts)) if counts else None,
        },
    )

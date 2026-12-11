from __future__ import annotations

from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from dagda import days
from trackers.goals import page, services


@require_GET
def goals_page(request):
    today = days.today()
    variant = request.GET.get("v", "a")
    return render(
        request,
        "goals/goals.html",
        {
            "today": today,
            "v": variant if variant in ("a", "b") else "a",
            "groups": page.groups(today),
            "weight": page.weight_card(today),
            "rest": page.rest_days(today),
            "changes": page.changes(),
            "metrics": page.settable(),
        },
    )


def _number(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


@require_POST
def set_goal(request):
    key = request.POST.get("metric", "")
    value = _number(request.POST.get("target"))
    m = services.metric(key)
    if m is None or value is None or value <= 0:
        messages.error(request, "Pick a goal and type a number.")
        return redirect("goals:page")
    due = days.parse_day(request.POST.get("due")) if key == "weight" else None
    try:
        if key == "weight" and due is None:
            raise ValueError("A weight goal needs a date to reach it by.")
        services.set_goal(key, value, due=due)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("goals:page")
    messages.success(request, f"{m.label} goal saved, from today.")
    return redirect("goals:page")


@require_POST
def stop_goal(request, key: str):
    m = services.metric(key)
    if m is not None:
        services.stop_goal(key)
        messages.success(request, f"{m.label} goal stopped.")
    return redirect("goals:page")


@require_POST
def rest_day(request):
    day = days.parse_day(request.POST.get("day")) or days.today()
    rest = request.POST.get("rest") == "1"
    services.set_rest(day, rest, request.POST.get("note", "")[:200])
    messages.success(request, f"{day:%a %d %b} {'is a rest day' if rest else 'counts again'}.")
    return redirect("goals:page")


@require_POST
def use_suggestion(request):
    value = _number(request.POST.get("kcal"))
    if value and 1000 <= value <= 6000:
        services.set_goal("kcal", value)
        messages.success(request, f"Calories goal set to {value:,.0f} kcal from today.")
    return redirect("goals:page")

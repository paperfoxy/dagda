from __future__ import annotations

from datetime import date, timedelta

from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from journal.models import nutrition_targets
from trackers.meals import services
from trackers.meals.forms import FoodForm, MealForm, MealItemFormSet
from trackers.meals.models import Food, Meal

STRIP_SIDE = 3  # days shown either side of the selected one
GAUGE_SEGMENTS = 12  # segments in each bar, whatever the scale
RING_COLOURS = ("protein", "carbs", "fat")


@require_GET
def day_view(request, day: str | None = None):
    today = timezone.localdate()
    if day is None:
        the_day = today
    else:
        try:
            the_day = date.fromisoformat(day)
        except ValueError as exc:
            raise Http404("Not a date.") from exc
    totals = services.day_totals(the_day)
    for meal in totals.meals:
        meal.totals = meal.nutrition()
        meal.ring = ring(meal.totals)
    return render(
        request,
        "meals/day.html",
        {
            "day": the_day,
            "meals": totals.meals,
            "total": totals.total,
            "is_today": the_day == today,
            "strip": day_strip(the_day, today),
            "gauges": gauges(totals.total, nutrition_targets(request.user)),
            "common_foods": common_foods(),
        },
    )


def day_strip(selected: date, today: date) -> list[dict]:
    """The days around the selected one, which sits in the middle. Each knows if it
    is today, selected, or has meals logged."""
    first = selected - timedelta(days=STRIP_SIDE)
    last = selected + timedelta(days=STRIP_SIDE)
    filled = set(
        Meal.objects.filter(date__range=(first, last)).values_list("date", flat=True).distinct()
    )
    days = []
    for offset in range(STRIP_SIDE * 2 + 1):
        d = first + timedelta(days=offset)
        days.append(
            {
                "date": d,
                "url": reverse("meals:day", args=[d.isoformat()]),
                "today": d == today,
                "selected": d == selected,
                "filled": d in filled,
            }
        )
    return days


def gauges(total, targets: dict[str, int]) -> list[dict]:
    """The four LCD bar gauges: kcal, carbs, fat and protein against the day's targets.

    The scale runs from 0 to the target. Going over stretches the scale to the
    value, so the target tick moves down and the segments above it turn red.
    The top lit segment fills part way, so the bar grows smoothly.
    """
    rows = [
        ("kcal", "kcal", total.kcal, "", 4),
        ("carbs", "carbs", total.carbs_g, "g", 3),
        ("fat", "fat", total.fat_g, "g", 3),
        ("protein", "protein", total.protein_g, "g", 3),
    ]
    out = []
    for key, label, value, unit, width in rows:
        target = targets[key] or 1
        value = max(0.0, float(value or 0))
        top = max(value, target)
        mark = target / top  # where the target tick sits, as a share of the height
        filled = value / top * GAUGE_SEGMENTS
        segments = []
        for n in range(GAUGE_SEGMENTS - 1, -1, -1):  # top first, as drawn
            fill = min(1.0, max(0.0, filled - n))
            segments.append(
                {
                    "fill": round(fill * 100),
                    "lit": fill > 0,
                    "over": (n + 0.5) / GAUGE_SEGMENTS > mark,
                }
            )
        out.append(
            {
                "key": key,
                "label": label,
                "value": value,
                "unit": unit,
                "target": targets[key],
                "percent": round(value * 100 / target),
                "segments": segments,
                "ticks": [
                    {"label": 0, "pos": 0},
                    {"label": round(targets[key] / 2), "pos": round(mark * 50, 2)},
                    {"label": targets[key], "pos": round(mark * 100, 2)},
                ],
                "digits": seven_seg(round(value), width),
            }
        )
    return out


# Seven-segment digits: which segments each digit lights, and where each segment
# sits in a 24 x 44 cell.
SEVEN_SEG_DIGITS = {
    "0": "abcdef", "1": "bc", "2": "abdeg", "3": "abcdg", "4": "bcfg",
    "5": "acdfg", "6": "acdefg", "7": "abc", "8": "abcdefg", "9": "abcdfg",
}  # fmt: skip


def _hseg(y: int) -> str:
    return f"5,{y} 7,{y - 2} 17,{y - 2} 19,{y} 17,{y + 2} 7,{y + 2}"


def _vseg(x: int, y1: int, y2: int) -> str:
    return f"{x},{y1} {x + 2},{y1 + 2} {x + 2},{y2 - 2} {x},{y2} {x - 2},{y2 - 2} {x - 2},{y1 + 2}"


SEVEN_SEG_SHAPES = {
    "a": _hseg(3),
    "b": _vseg(20, 4, 21),
    "c": _vseg(20, 23, 40),
    "d": _hseg(41),
    "e": _vseg(4, 23, 40),
    "f": _vseg(4, 4, 21),
    "g": _hseg(22),
}


def seven_seg(number: int, width: int) -> list[list[dict]]:
    """A number as `width` seven-segment cells; unused leading cells stay dark.

    A number too big for the cells shows as all nines.
    """
    text = str(min(max(number, 0), 10**width - 1)).rjust(width)
    return [
        [
            {"points": pts, "on": name in SEVEN_SEG_DIGITS.get(ch, "")}
            for name, pts in SEVEN_SEG_SHAPES.items()
        ]
        for ch in text
    ]


def ring(nutrition) -> list[dict]:
    """The macro ring's arcs as SVG dash values on a circle of circumference 100."""
    split = nutrition.split
    arcs, start = [], 0
    for name in RING_COLOURS:
        share = split[name]
        arcs.append(
            {
                "name": name,
                "share": share,
                "dash": share,
                "gap": 100 - share,
                "offset": (25 - start) % 100,
            }
        )
        start += share
    return arcs


def common_foods(limit: int = 8) -> list[Food]:
    """The foods logged most often, for the side panel until meal prep exists."""
    return list(
        Food.objects.annotate(uses=Count("meal_items"))
        .filter(uses__gt=0)
        .order_by("-uses", "name")[:limit]
    )


@require_http_methods(["GET", "POST"])
def meal_edit(request, pk: int):
    meal = get_object_or_404(Meal, pk=pk)
    data = request.POST if request.method == "POST" else None
    form = MealForm(data, instance=meal)
    items = MealItemFormSet(
        data, queryset=meal.items.select_related("food", "dish"), prefix="items"
    )
    if request.method == "POST" and form.is_valid() and items.is_valid():
        with transaction.atomic():
            meal = form.save()
            items.save()
            meal.dishes.filter(items__isnull=True).delete()  # dishes left with no food
            if not meal.items.exists():
                day = meal.date
                meal.delete()
                messages.success(request, "Removed every food, so the meal was deleted.")
                return redirect("meals:day", day.isoformat())
        messages.success(request, "Meal saved.")
        return redirect(meal)
    return render(request, "meals/meal_edit.html", {"meal": meal, "form": form, "items": items})


@require_http_methods(["GET", "POST"])
def meal_delete(request, pk: int):
    meal = get_object_or_404(Meal, pk=pk)
    if request.method == "POST":
        day = meal.date
        meal.delete()
        messages.success(request, "Meal deleted.")
        return redirect("meals:day", day.isoformat())
    return render(request, "meals/meal_delete.html", {"meal": meal})


@require_GET
def food_list(request):
    foods = Food.objects.all()
    return render(request, "meals/food_list.html", {"foods": foods})


@require_http_methods(["GET", "POST"])
def food_edit(request, pk: int):
    food = get_object_or_404(Food, pk=pk)
    form = FoodForm(request.POST or None, instance=food)
    if food.is_recipe:
        form = None
    if request.method == "POST" and form is not None and form.is_valid():
        with transaction.atomic():
            food = form.save(commit=False)
            food.is_estimate = False  # checked by the person now
            food.save()
            services.refresh_recipes_using(food)
        messages.success(request, f"Saved {food.name}.")
        return redirect("meals:food_list")
    return render(request, "meals/food_edit.html", {"food": food, "form": form})

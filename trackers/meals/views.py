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
GAUGE_SEGMENTS = 12  # 10 to reach the target, 2 more for going over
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
    """The four LED bar gauges: kcal, carbs, fat and protein against the day's targets."""
    rows = [
        ("kcal", "kcal", total.kcal, ""),
        ("carbs", "carbs", total.carbs_g, "g"),
        ("fat", "fat", total.fat_g, "g"),
        ("protein", "protein", total.protein_g, "g"),
    ]
    out = []
    for key, label, value, unit in rows:
        target = targets[key] or 1
        lit = min(GAUGE_SEGMENTS, round(value * 10 / target))
        out.append(
            {
                "key": key,
                "label": label,
                "value": value,
                "unit": unit,
                "target": targets[key],
                "half": round(targets[key] / 2),
                "percent": round(value * 100 / target),
                # top first, as drawn; segments past the target are the over zone
                "segments": [
                    {"lit": n <= lit, "over": n > 10} for n in range(GAUGE_SEGMENTS, 0, -1)
                ],
            }
        )
    return out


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

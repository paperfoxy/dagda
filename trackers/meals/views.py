from __future__ import annotations

from datetime import date, timedelta

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from trackers.meals import services
from trackers.meals.forms import FoodForm, MealForm, MealItemFormSet
from trackers.meals.models import Food, Meal


@require_GET
def day_view(request, day: str | None = None):
    if day is None:
        the_day = timezone.localdate()
    else:
        try:
            the_day = date.fromisoformat(day)
        except ValueError as exc:
            raise Http404("Not a date.") from exc
    totals = services.day_totals(the_day)
    today = timezone.localdate()
    return render(
        request,
        "meals/day.html",
        {
            "day": the_day,
            "meals": totals.meals,
            "total": totals.total,
            "previous": the_day - timedelta(days=1),
            "next": the_day + timedelta(days=1) if the_day < today else None,
            "is_today": the_day == today,
        },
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

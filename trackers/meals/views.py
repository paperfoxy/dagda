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

from dagda.segments import SEVEN_SEG_DIGITS, SEVEN_SEG_SHAPES, seven_seg  # noqa: F401
from journal.models import nutrition_targets
from trackers.meals import services
from trackers.meals.forms import FoodForm, MealForm, MealItemFormSet
from trackers.meals.models import Dish, Food, Meal, Nutrition

STRIP_SIDE = 3  # days shown either side of the selected one
GAUGE_SEGMENTS = 12  # segments in each bar, whatever the scale
RING_COLOURS = ("protein", "carbs", "fat")
RING_GAP = 1.6  # a small break between ring segments, in hundredths of the circle
MEAL_LINES = 5  # food lines a meal card shows, so it never grows past its LCD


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
    targets = nutrition_targets(request.user)
    for meal in totals.meals:
        meal.totals = meal.nutrition()
        meal.ring = ring(meal.totals)
        meal.lines = meal_lines(meal.groups())
    return render(
        request,
        "meals/day.html",
        {
            "day": the_day,
            "meals": totals.meals,
            "total": totals.total,
            "is_today": the_day == today,
            "strip": day_strip(the_day, today),
            "gauges": gauges(totals.total, targets),
            "week": week_glance(the_day, targets),
            "left": left_to_go(totals.total, targets),
            "quick_adds": quick_adds() if the_day == today else [],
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
                    {"label": round(targets[key] / 2), "pos": round(mark * 50, 2)},
                    {"label": targets[key], "pos": round(mark * 100, 2)},
                ],
                "digits": seven_seg(round(value), width),
            }
        )
    return out


def ring(nutrition) -> list[dict]:
    """The macro ring's arcs as SVG dash values on a circle of circumference 100,
    with a small break between segments when there is more than one."""
    split = nutrition.split
    gap = RING_GAP if sum(1 for n in RING_COLOURS if split[n]) > 1 else 0
    arcs, start = [], 0
    for name in RING_COLOURS:
        share = split[name]
        dash = max(share - gap, 0) if share else 0
        arcs.append(
            {
                "name": name,
                "share": share,
                "dash": dash,
                "gap": 100 - dash,
                "offset": round((25 - start - gap / 2) % 100, 2),
            }
        )
        start += share
    return arcs


def _line(kind, name, amount, nutrition) -> dict:
    return {
        "kind": kind,
        "name": name,
        "amount": amount,
        "kcal": nutrition.kcal,
        "estimated": nutrition.estimated,
    }


def _others(kind, rows) -> dict:
    total = Nutrition()
    for row in rows:
        total = total + row
    return _line(kind, "Others", "", total)


def meal_lines(groups, limit: int = MEAL_LINES) -> list[dict]:
    """The food lines for a meal card, at most `limit` of them.

    Everything shows when it fits. Otherwise dishes collapse first, the dish with
    the most lines showing first: a dish keeps its largest ingredients (by kcal, in
    their logged order) and sums the rest into an "Others" line, down to just the
    dish's own line. If loose entries still don't fit, the largest stay and the
    rest are summed into "Others" at the bottom.
    """
    entries = []
    for group in groups:
        if group.dish:
            items = [(item, item.nutrition()) for item in group.items]
            entries.append({"group": group, "items": items, "shown": len(items)})
        else:
            item = group.items[0]
            entries.append({"item": item, "nutrition": item.nutrition()})

    def size(entry) -> int:
        if "item" in entry:
            return 1
        shown, n = entry["shown"], len(entry["items"])
        return 1 if shown == 0 else 1 + shown + (1 if shown < n else 0)

    dishes = [e for e in entries if "group" in e]
    while sum(size(e) for e in entries) > limit:
        open_dishes = [d for d in dishes if d["shown"] > 0]
        if not open_dishes:
            break
        dish = max(open_dishes, key=size)
        step = 2 if dish["shown"] == len(dish["items"]) else 1
        dish["shown"] = max(0, dish["shown"] - step)

    def nutrition_of(entry):
        return entry["nutrition"] if "item" in entry else entry["group"].nutrition()

    kept, rest = entries, []
    if len(entries) > limit:
        by_size = sorted(entries, key=lambda e: nutrition_of(e).kcal, reverse=True)
        keep = {id(e) for e in by_size[: limit - 1]}
        kept = [e for e in entries if id(e) in keep]
        rest = [e for e in entries if id(e) not in keep]

    lines = []
    for entry in kept:
        if "item" in entry:
            item = entry["item"]
            lines.append(_line("item", item.display_name, item.amount_label, entry["nutrition"]))
            continue
        group, items, shown = entry["group"], entry["items"], entry["shown"]
        lines.append(_line("dish", group.dish.name, "", group.nutrition()))
        if shown == 0:
            continue
        largest = sorted(items, key=lambda pair: pair[1].kcal, reverse=True)[:shown]
        keep = {id(pair) for pair in largest}
        for pair in items:
            if id(pair) in keep:
                item, nutrition = pair
                lines.append(_line("dish-item", item.display_name, item.amount_label, nutrition))
        if shown < len(items):
            lines.append(
                _others("dish-others", [pair[1] for pair in items if id(pair) not in keep])
            )
    if rest:
        lines.append(_others("others", [nutrition_of(e) for e in rest]))
    return lines


MACROS = (("carbs", "carbs_g"), ("fat", "fat_g"), ("protein", "protein_g"))
WEEK_SCALE = 1.25  # the week chart's bars top out at 125% of target; the target line sits at 80%


def week_glance(selected: date, targets: dict[str, int]) -> list[dict]:
    """The seven days of the day strip as small bars: kcal and each macro as a share
    of its target, capped at the top of the chart."""
    days = []
    for offset in range(-STRIP_SIDE, STRIP_SIDE + 1):
        day = selected + timedelta(days=offset)
        total = services.day_totals(day).total
        bars = []
        for key, attr in (("kcal", "kcal"), *MACROS):
            share = getattr(total, attr) / (targets[key] or 1)
            bars.append(
                {
                    "key": key,
                    "height": round(min(share, WEEK_SCALE) / WEEK_SCALE * 100),
                    "over": share > 1,
                }
            )
        days.append(
            {
                "date": day,
                "url": reverse("meals:day", args=[day.isoformat()]),
                "selected": offset == 0,
                "kcal": total.kcal,
                "bars": bars,
            }
        )
    return days


def left_to_go(total, targets: dict[str, int]) -> dict:
    """What is left of each target for the day, and a common food that would close
    the biggest macro gap without going past the kcal left."""
    rows = [{"key": "kcal", "unit": "", "left": targets["kcal"] - total.kcal}]
    rows += [
        {"key": key, "unit": "g", "left": targets[key] - getattr(total, attr)}
        for key, attr in MACROS
    ]
    return {"rows": rows, "suggestion": suggest_food(total, targets)}


SUGGEST_MAX_GRAMS = 250  # the most a suggestion offers of a food measured by weight


def suggest_food(total, targets: dict[str, int]) -> dict | None:
    """A common food, in a sensible portion that fits the kcal left, that closes
    most of the bigger gap of protein or carbs (whichever is further from target)."""
    kcal_left = targets["kcal"] - total.kcal
    gaps = [
        (key, attr, targets[key] - getattr(total, attr), targets[key])
        for key, attr in (("protein", "protein_g"), ("carbs", "carbs_g"))
        if targets[key] and targets[key] - getattr(total, attr) > 0
    ]
    if kcal_left <= 50 or not gaps:
        return None
    key, attr, gap, _ = max(gaps, key=lambda g: g[2] / g[3])
    best = None
    for food in common_foods():
        per, kcal = getattr(food, attr), food.kcal  # per basis: 100 g or one serving
        if per <= 0 or kcal <= 0:
            continue
        if food.basis == Food.Basis.PER_SERVING:
            if kcal > kcal_left:
                continue
            scale, amount = 1.0, f"1 {food.serving_label or 'serving'}"
        else:
            grams = min(gap / per, kcal_left / kcal, SUGGEST_MAX_GRAMS / 100) * 100
            grams = round(grams / 10) * 10
            if grams < 30:
                continue
            scale, amount = grams / 100, f"{grams:g} g"
        gives = per * scale
        score = (min(gives, gap), -kcal * scale)
        if best is None or score > best[0]:
            best = (score, food, amount, gives, kcal * scale)
    if best is None:
        return None
    _, food, amount, gives, kcal = best
    return {"food": food, "amount": amount, "gives": round(gives), "kcal": round(kcal), "key": key}


def quick_adds(limit: int = 12) -> list[dict]:
    """Keys for the dishes and foods logged most often. Each sends the last amount
    used, as an entry, the same as typing it on the dashboard. The page shows as
    many as fit the screen."""
    keys = []
    dishes = Dish.objects.values("name").annotate(uses=Count("id")).order_by("-uses", "name")[:2]
    for dish in dishes:
        keys.append({"label": dish["name"], "text": dish["name"].lower()})
    for food in common_foods(limit):
        last = food.meal_items.filter(dish=None).order_by("-id").first()
        if last is None:
            continue
        keys.append({"label": food.name, "text": str(last)})
        if len(keys) >= limit:
            break
    return keys


def common_foods(limit: int = 8) -> list[Food]:
    """The foods logged most often, for the side panel until meal prep exists."""
    return list(
        Food.objects.annotate(uses=Count("meal_items"))
        .filter(uses__gt=0)
        .order_by("-uses", "name")[:limit]
    )


MEAL_VIEW_OPTIONS = ("a", "b", "c")  # WIP: design options for Ben to pick from (?mv=)


@require_GET
def meal_view(request, pk: int):
    """One meal in full: every food with its amount and macros, the macro ring, how
    much of the day's targets it made up, and the entry it came from. Editing starts
    from here."""
    meal = get_object_or_404(Meal.objects.select_related("source_entry"), pk=pk)
    targets = nutrition_targets(request.user)
    totals = meal.nutrition()
    day = services.day_totals(meal.date)
    for m in day.meals:
        m.totals = m.nutrition()
    siblings = list(day.meals)
    index = next((i for i, m in enumerate(siblings) if m.pk == meal.pk), 0)
    groups = []
    for group in meal.groups():
        rows = [
            {"name": item.display_name, "amount": item.amount_label(), "n": item.nutrition()}
            for item in group.items
        ]
        groups.append(
            {
                "dish": group.dish,
                "rows": rows,
                "n": group.nutrition(),
                "big": max(rows, key=lambda r: r["n"].kcal) if rows else None,
                "ring": ring(group.nutrition()),
            }
        )
    for group in groups:
        for row in group["rows"]:
            row["bars"] = macro_bar(row["n"])
    loose_total = Nutrition()
    for group in groups:
        if not group["dish"]:
            loose_total = loose_total + group["n"]
    option = request.GET.get("mv", "a")
    return render(
        request,
        "meals/meal_view.html",
        {
            "meal": meal,
            "totals": totals,
            "ring": ring(totals),
            "groups": groups,
            "loose": [g for g in groups if not g["dish"]],
            "loose_total": loose_total,
            "loose_ring": ring(loose_total),
            "dishes": [g for g in groups if g["dish"]],
            "gauges": meal_gauges(totals, day.total, targets),
            "share": meal_share(totals, day.total, targets),
            "siblings": siblings,
            "prev": siblings[index - 1] if index > 0 else None,
            "next": siblings[index + 1] if index + 1 < len(siblings) else None,
            "digits": seven_seg(round(totals.kcal), 4),
            "mv": option if option in MEAL_VIEW_OPTIONS else "a",
        },
    )


def macro_bar(nutrition) -> list[dict]:
    """A food's energy split as three widths (percent), for a thin stacked bar."""
    return [{"name": n, "share": nutrition.split[n]} for n in RING_COLOURS]


def meal_share(meal, day, targets: dict[str, int]) -> list[dict]:
    """The meal's kcal and macros as a share of the day's target and of the day so far."""
    out = []
    for key, attr in (("kcal", "kcal"), *MACROS):
        value, whole, target = getattr(meal, attr), getattr(day, attr), targets[key] or 1
        top = max(whole, target)
        out.append(
            {
                "key": key,
                "value": value,
                "unit": "" if key == "kcal" else "g",
                "of_target": round(value * 100 / target),
                "of_day": round(value * 100 / whole) if whole else 0,
                "rest_w": round((whole - value) * 100 / top, 1),
                "meal_w": round(value * 100 / top, 1),
                "target_at": round(target * 100 / top, 1),
            }
        )
    return out


def meal_gauges(meal, day, targets: dict[str, int]) -> list[dict]:
    """The day page's four gauges, with this meal lit bright on top of the rest of
    the day (dim). The digits show the meal's own totals."""
    out = gauges(day, targets)
    for g, (attr, width) in zip(
        out, (("kcal", 4), ("carbs_g", 3), ("fat_g", 3), ("protein_g", 3)), strict=True
    ):
        value = max(0.0, float(getattr(meal, attr) or 0))
        top = max(g["value"], g["target"] or 1)
        rest = (g["value"] - value) / top * GAUGE_SEGMENTS
        for i, seg in enumerate(g["segments"]):
            n = GAUGE_SEGMENTS - 1 - i
            seg["rest"] = round(min(1.0, max(0.0, rest - n)) * 100)
        g["meal_value"] = value
        g["meal_percent"] = round(value * 100 / (g["target"] or 1))
        g["digits"] = seven_seg(round(value), width)
    return out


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

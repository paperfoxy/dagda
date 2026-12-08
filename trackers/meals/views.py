from __future__ import annotations

import math
from datetime import date, timedelta

from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from dagda import days
from dagda.security import safe_next
from dagda.segments import SEVEN_SEG_DIGITS, SEVEN_SEG_SHAPES, seven_seg  # noqa: F401
from journal.models import nutrition_targets
from trackers.meals import services
from trackers.meals.forms import FoodForm, MealForm, MealItemFormSet
from trackers.meals.models import Dish, Food, Meal, MealItem, Nutrition, RecipeRating

STRIP_SIDE = 3  # days shown either side of the selected one
GAUGE_SEGMENTS = 12  # segments in each bar, whatever the scale
RING_COLOURS = ("protein", "carbs", "fat")
RING_GAP = 1.6  # a small break between ring segments, in hundredths of the circle
MEAL_LINES = 5  # food lines a meal card shows, so it never grows past its LCD
WATER_STEP_ML = 250  # a water segment until Ben's glass is measured
WATER_MAX_SEGMENTS = 30  # past this a segment holds more, so the strip stays readable


@require_GET
def day_view(request, day: str | None = None):
    today = days.today()
    if day is None:
        the_day = today
    else:
        the_day = days.parse_day(day)
        if the_day is None:
            raise Http404("Not a date.")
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
            "water": water_gauge(the_day, request.user),
        },
    )


def water_gauge(day: date, user) -> dict | None:
    """The day's water and tea as a flat strip under the macro gauges (Ben, 6 Dec:
    option A). Each segment is one of Ben's glasses, or 250 ml until the glass is
    measured, so the lit count reads as glasses drunk. The strip runs to the goal, or
    past it to what was drunk; once past the goal, a line marks where it falls and the
    segments beyond it turn red. None when
    Water is switched off."""
    from agent.registry import registry
    from journal.models import water_goal_ml
    from trackers.water.models import Container
    from trackers.water.services import day_total

    if registry.get("water") is None:
        return None
    glass = Container.objects.filter(name="glass", ml__isnull=False).first()
    step = glass.ml if glass else WATER_STEP_ML
    goal = water_goal_ml(user) or step
    value = day_total(day)
    count = min(WATER_MAX_SEGMENTS, max(1, math.ceil(max(value, goal) / step)))
    step = max(step, math.ceil(max(value, goal) / count))  # only grows past the cap
    segments = []
    for n in range(count):
        fill = min(1.0, max(0.0, value / step - n))
        over = value > goal and (n + 0.5) * step > goal
        segments.append({"fill": round(fill * 100), "lit": fill > 0, "over": over})
    return {
        "ml": value,
        "goal": goal,
        "step": step,
        "per": f"a {glass.name} ({step} ml)" if glass and step == glass.ml else f"{step} ml",
        "percent": round(value * 100 / goal),
        "segments": segments,
        # Ben (7 Dec): no red segments and no goal line until the goal is passed.
        "mark": round(goal / (count * step) * 100, 2) if value > goal else None,
    }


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


def scale_ticks(target: int, top: float) -> list[dict]:
    """Scale numbers every 20% of the target (Ben, 7 Dec): 20, 40, 60, 80 and 100%,
    then one more per 20% over, up to the top of the scale (top = value / target when
    over, else 1). pos is the height as a percentage; goal marks the 100% one."""
    ticks = []
    for q in range(1, int(top * 5 + 1e-9) + 1):
        ticks.append(
            {"label": round(target * q / 5), "pos": round(q * 20 / top, 2), "goal": q == 5}
        )
    return ticks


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
                "ticks": scale_ticks(targets[key], top / target),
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


@require_GET
def meal_view(request, pk: int):
    """One meal in full: every food with its amount, kcal and energy split, the macro
    ring, its share of the day's targets, and the entry it came from. A drum turns
    between the day's meals. Editing starts from here."""
    meal = get_object_or_404(Meal.objects.select_related("source_entry"), pk=pk)
    targets = nutrition_targets(request.user)
    totals = meal.nutrition()
    day = services.day_totals(meal.date)
    siblings = list(day.meals)
    index = next((i for i, m in enumerate(siblings) if m.pk == meal.pk), 0)
    groups = []
    for group in meal.groups():
        rows = []
        for item in group.items:
            nutrition = item.nutrition()
            rows.append(
                {
                    "name": item.display_name,
                    "food": item.food,
                    "amount": item.amount_label(),
                    "n": nutrition,
                }
            )
        diffs = services.dish_differences(group.dish) if group.dish else []
        groups.append({"dish": group.dish, "rows": rows, "n": group.nutrition(), "diffs": diffs})
    share = meal_share(totals, day.total, targets)
    sources = macro_sources(groups, totals)
    return render(
        request,
        "meals/meal_view.html",
        {
            "sources": sources,
            "meal": meal,
            "totals": totals,
            "ring": ring(totals),
            "groups": groups,
            "share": share,
            "kcal_share": share[0]["of_target"],
            "siblings": siblings,
            "prev": siblings[index - 1] if index > 0 else None,
            "next": siblings[index + 1] if index + 1 < len(siblings) else None,
            "digits": seven_seg(round(totals.kcal), 4),
        },
    )


SOURCE_KEYS = (
    ("kcal", "kcal", ""),
    ("carbs", "carbs_g", "g"),
    ("fat", "fat_g", "g"),
    ("protein", "protein_g", "g"),
)


def macro_sources(groups: list[dict], totals) -> list[dict]:
    """Which foods gave the meal its kcal and each macro, for the meal view's sources
    table. Puts a `srcs` list (one cell per macro, in SOURCE_KEYS order: value, percent
    of the meal's total, and whether it's the biggest source) on every food row and on
    every dish, and returns the table's columns with the meal's totals."""
    rows = [r for g in groups for r in g["rows"]]
    columns = []
    for key, attr, unit in SOURCE_KEYS:
        whole = getattr(totals, attr) or 0
        biggest = max((getattr(r["n"], attr) for r in rows), default=0)
        crowned = False
        for r in rows:
            value = getattr(r["n"], attr)
            # One food wears the mark per column, even when two tie.
            top = not crowned and value > 0 and value == biggest
            crowned = crowned or top
            r.setdefault("srcs", []).append(source_cell(key, value, whole, top))
        for g in groups:
            if g["dish"]:
                g.setdefault("srcs", []).append(
                    source_cell(key, getattr(g["n"], attr), whole, False)
                )
        columns.append({"key": key, "total": whole, "unit": unit})
    return columns


def source_cell(key: str, value: float, whole: float, top: bool) -> dict:
    return {
        "key": key,
        "value": value,
        "pct": round(value * 100 / whole) if whole else 0,
        "top": top,
    }


def macro_bar(nutrition) -> list[dict]:
    """A food's energy split as three shares, for a thin stacked bar."""
    split = nutrition.split
    return [{"name": name, "share": split[name]} for name in RING_COLOURS]


def meal_share(meal, day, targets: dict[str, int]) -> list[dict]:
    """The meal's kcal and macros against the day: its share of the target, and bar
    widths (percent of the longer of the day's total and the target) for the rest of
    the day, this meal, and where the target falls."""
    out = []
    for key, attr in (("kcal", "kcal"), *MACROS):
        value, whole, target = getattr(meal, attr), getattr(day, attr), targets[key] or 1
        top = max(whole, target)
        out.append(
            {
                "key": key,
                "value": value,
                "of_target": round(value * 100 / target),
                "rest_w": round((whole - value) * 100 / top, 1),
                "meal_w": round(value * 100 / top, 1),
                "target_at": round(target * 100 / top, 1),
            }
        )
    return out


def _read_adds(request) -> tuple[list[tuple[Food, float]], list[str]]:
    """The add rows of a meal form: add_food-N (a food or recipe pk) and add_amount-N.
    Rows with no food picked are skipped."""
    adds, errors = [], []
    for key in sorted(k for k in request.POST if k.startswith("add_food-")):
        pk = request.POST.get(key, "")
        if not pk.isdigit():
            continue
        food = Food.objects.filter(pk=int(pk)).first()
        if food is None:
            errors.append("A picked food no longer exists.")
            continue
        raw = (request.POST.get("add_amount-" + key.removeprefix("add_food-")) or "").strip()
        try:
            amount = float(raw)
        except ValueError:
            amount = 0
        if amount <= 0:
            errors.append(f"{food.name}: give an amount.")
            continue
        try:
            if food.is_recipe:
                services.recipe_share(food, None, amount)
            elif food.basis == Food.Basis.PER_SERVING:
                food.nutrition_for(servings=amount)
            else:
                food.nutrition_for(grams=amount)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        adds.append((food, amount))
    return adds, errors


def _edit_rows(items) -> list[dict]:
    """Each row's nutrition per gram and per serving (where known), so the page can
    total the meal as amounts change; rows grouped by dish as on the meal view."""
    groups: list[dict] = []
    for f in items:
        food = f.instance.food
        for unit, kw in (("g", {"grams": 1}), ("s", {"servings": 1})):
            try:
                setattr(f, f"per_{unit}", food.nutrition_for(**kw))
            except ValueError:
                setattr(f, f"per_{unit}", None)
        try:
            f.n = f.instance.nutrition()
        except (ValueError, TypeError):
            f.n = Nutrition()
        f.bars = macro_bar(f.n)
        dish = f.instance.dish
        if dish is not None and groups and groups[-1]["dish"] == dish:
            groups[-1]["forms"].append(f)
        else:
            groups.append({"dish": dish, "forms": [f]})
    return groups


def _picked(request) -> list[dict]:
    """Add rows to show again after a failed save, with their food still picked."""
    rows = []
    for key in sorted(k for k in request.POST if k.startswith("add_food-")):
        pk = request.POST.get(key, "")
        food = Food.objects.filter(pk=int(pk)).first() if pk.isdigit() else None
        if food is not None:
            row = _search_row(food)
            row["amount"] = request.POST.get("add_amount-" + key.removeprefix("add_food-"), "")
            rows.append(row)
    return rows


@require_http_methods(["GET", "POST"])
def meal_new(request):
    """Make a meal by hand: its type, day and time, then foods and recipes picked with
    the LCD search box. No brigit. A breakfast, lunch or dinner that day already has
    joins it, as when one is moved there."""
    try:
        day = date.fromisoformat(request.GET.get("day", ""))
    except ValueError:
        day = days.today()
    # Today's meal is assumed to be now, like a logged one with no time.
    now = (
        timezone.localtime().time().replace(second=0, microsecond=0)
        if day == days.today()
        else None
    )
    meal_type = request.GET.get("type")
    if meal_type not in Meal.Type.values:
        meal_type = services.infer_meal_type(now)
    meal = Meal(date=day, meal_type=meal_type, user=request.user, time=now)
    form = MealForm(request.POST or None, instance=meal)
    adds, add_errors = ([], [])
    if request.method == "POST":
        adds, add_errors = _read_adds(request)
        if not adds and not add_errors:
            add_errors.append("Add at least one food.")
        if form.is_valid() and not add_errors:
            with transaction.atomic():
                meal = form.save(commit=False)
                meal.user = request.user
                meal.save()
                for food, amount in adds:
                    services.add_to_meal(meal, food, amount)
                kept = services.merge_into_open_meal(meal)
            if kept is not meal:
                messages.success(
                    request, f"Added to that day's {kept.get_meal_type_display().lower()}."
                )
            else:
                messages.success(request, f"Saved {kept.get_meal_type_display().lower()}.")
            return redirect("meals:meal", kept.pk)
    items = MealItemFormSet(None, queryset=MealItem.objects.none(), prefix="items")
    totals = Nutrition()
    return render(
        request,
        "meals/meal_edit.html",
        {
            "meal": meal,
            "is_new": True,
            "form": form,
            "items": items,
            "groups": [],
            "totals": totals,
            "ring": ring(totals),
            "types": Meal.Type.choices,
            "add_errors": add_errors,
            "picked": _picked(request) if request.method == "POST" else [],
            "saved": _day_so_far(day),
            "saved_note": (
                "A breakfast, lunch or dinner the day already has takes these foods in. "
                "Snacks stay separate."
            ),
            "cancel_url": reverse("meals:day", args=[day.isoformat()]),
        },
    )


def _day_so_far(day: date) -> list[tuple[str, str]]:
    """The new meal page's side third: the day's meals and totals so far."""
    totals = services.day_totals(day)
    rows = [(f"{day:%a %-d %b}", "")]
    for m in totals.meals:
        rows.append((m.get_meal_type_display().lower(), f"{m.nutrition().kcal:.0f} kcal"))
    n = totals.total
    rows += [("day kcal", f"{n.kcal:.0f}"), ("protein", f"{n.protein_g:.0f} g")]
    return rows


@require_http_methods(["GET", "POST"])
def meal_edit(request, pk: int):
    meal = get_object_or_404(Meal, pk=pk)
    data = request.POST if request.method == "POST" else None
    saved = _saved_meal(meal)  # before the form writes onto the instance
    form = MealForm(data, instance=meal)
    items = MealItemFormSet(
        data, queryset=meal.items.select_related("food", "dish"), prefix="items"
    )
    add_errors = []
    if request.method == "POST":
        adds, add_errors = _read_adds(request)
    if request.method == "POST" and form.is_valid() and items.is_valid() and not add_errors:
        with transaction.atomic():
            meal = form.save()
            items.save()
            for food, amount in adds:
                services.add_to_meal(meal, food, amount)
            meal.dishes.filter(items__isnull=True).delete()  # dishes left with no food
            if not meal.items.exists():
                day = meal.date
                meal.delete()
                messages.success(request, "Removed every food, so the meal was deleted.")
                return redirect("meals:day", day.isoformat())
            kept = services.merge_into_open_meal(meal)
        if kept is not meal:
            messages.success(
                request, f"Saved, and joined that day's {kept.get_meal_type_display().lower()}."
            )
            return redirect("meals:meal", kept.pk)
        messages.success(request, "Meal saved.")
        return redirect("meals:meal", meal.pk)
    totals = meal.nutrition()
    return render(
        request,
        "meals/meal_edit.html",
        {
            "meal": meal,
            "form": form,
            "items": items,
            "groups": _edit_rows(items),
            "totals": totals,
            "ring": ring(totals),
            "types": Meal.Type.choices,
            "add_errors": add_errors,
            "picked": _picked(request) if request.method == "POST" else [],
            "saved": saved,
            "saved_note": "Saving changes only what you change here. The day's totals follow.",
            "cancel_url": reverse("meals:meal", args=[meal.pk]),
        },
    )


def _saved_meal(meal: Meal) -> list[tuple[str, str]]:
    """The edit page's side third: the meal as it is saved now (Ben, 8 Dec)."""
    n = meal.nutrition()
    est = "~" if n.estimated else ""
    return [
        ("meal", meal.get_meal_type_display()),
        ("day", f"{meal.date:%a %-d %b}"),
        ("time", f"{meal.time:%H:%M}" if meal.time else "–"),
        ("foods", str(meal.items.count())),
        ("kcal", f"{est}{n.kcal:.0f}"),
        ("carbs", f"{n.carbs_g:.0f} g"),
        ("fat", f"{n.fat_g:.0f} g"),
        ("protein", f"{n.protein_g:.0f} g"),
    ]


@require_http_methods(["GET", "POST"])
def meal_delete(request, pk: int):
    meal = get_object_or_404(Meal, pk=pk)
    if request.method != "POST":
        return redirect("meals:meal", meal.pk)  # deleting is a Delete key that flips to Confirm
    day = meal.date
    meal.delete()
    messages.success(request, "Meal deleted.")
    return redirect("meals:day", day.isoformat())


def food_in_use(food: Food) -> str:
    """Where a food or recipe is still used, as a short phrase, or "" when it can be
    deleted. Past meals and recipes hold on to their foods, so those must go first.
    Dishes made from a recipe don't count: they keep their copied foods and just
    lose the link back (Ben, 5 Dec)."""
    parts = []
    meals = food.meal_items.values("meal").distinct().count()
    if meals:
        parts.append(f"{meals} meal{'s' if meals != 1 else ''}")
    recipes = food.used_in.count()
    if recipes:
        parts.append(f"{recipes} recipe{'s' if recipes != 1 else ''}")
    return ", ".join(parts)


@require_http_methods(["GET", "POST"])
def food_delete(request, pk: int):
    """Delete a food or recipe nothing uses any more. A GET goes back to its page,
    where Delete flips to Confirm."""
    food = get_object_or_404(Food, pk=pk)
    if request.method != "POST":
        return redirect("meals:food", food.pk)
    in_use = food_in_use(food)
    if in_use:
        messages.error(request, f"{food.name} is still used in {in_use}, so it can't be deleted.")
        return redirect("meals:food", food.pk)
    recipe = food.is_recipe
    name = food.name
    food.delete()
    messages.success(request, f"{name} deleted.")
    return redirect("meals:recipe_list" if recipe else "meals:food_list")


@require_GET
def food_list(request):
    """Every saved food with its values, energy split and how much you use it.
    Sort by most used, A to Z or newest; filter to the estimates still to check.
    The side third lists those estimates and your most-used foods this month."""
    today = days.today()
    since_12w = today - timedelta(weeks=FOOD_WEEKS)
    since_30d = today - timedelta(days=30)
    uses: dict[int, dict] = {}
    for food_id, day in MealItem.objects.values_list("food_id", "meal__date"):
        u = uses.setdefault(food_id, {"all": 0, "w12": 0, "d30": 0, "last": None})
        u["all"] += 1
        u["w12"] += day >= since_12w
        u["d30"] += day >= since_30d
        u["last"] = max(u["last"] or day, day)
    foods = list(Food.objects.all())
    for food in foods:
        u = uses.get(food.pk, {"all": 0, "w12": 0, "d30": 0, "last": None})
        food.uses, food.uses_12w, food.uses_30d, food.last_had = (
            u["all"],
            u["w12"],
            u["d30"],
            u["last"],
        )
        food.bars = macro_bar(food.values)
    sort = request.GET.get("s") if request.GET.get("s") in ("used", "az", "new") else "used"
    if sort == "used":
        foods.sort(key=lambda f: (-f.uses_12w, -f.uses, f.name.lower()))
    elif sort == "new":
        foods.sort(key=lambda f: f.created_at, reverse=True)
    check = [f for f in foods if f.is_estimate and not f.is_recipe]
    shown = check if request.GET.get("f") == "check" else foods
    top = sorted((f for f in foods if f.uses_30d), key=lambda f: -f.uses_30d)[:6]
    return render(
        request,
        "meals/food_list.html",
        {
            "foods": shown,
            "count": len(foods),
            "sort": sort,
            "only_check": request.GET.get("f") == "check",
            "check": check,
            "top": top,
        },
    )


@require_http_methods(["GET", "POST"])
def food_edit(request, pk: int):
    food = get_object_or_404(Food, pk=pk)
    form = FoodForm(request.POST or None, instance=food)
    if food.is_recipe:
        form = None
    if request.method == "POST" and form is not None and form.is_valid():
        food = form.save(commit=False)
        try:
            services.check_measurable(food)
        except ValueError as exc:
            form.add_error(None, str(exc))
        else:
            with transaction.atomic():
                food.is_estimate = False  # checked by the person now
                food.save()
                services.refresh_recipes_using(food)
            messages.success(request, f"Saved {food.name}.")
            return redirect("meals:food", food.pk)
    saved = Food.objects.get(pk=food.pk)  # the values before this edit, for the side LCD
    return render(
        request,
        "meals/food_edit.html",
        {
            "food": food,
            "saved": saved,
            "form": form,
            "ring": ring(saved.values),
            "split": saved.values.split,
            "meal_count": saved.meal_items.values("meal").distinct().count(),
            "recipe_count": saved.used_in.count(),
            "num_fields": ["kcal", "protein_g", "carbs_g", "fat_g", "fibre_g"],
        },
    )


@require_http_methods(["GET", "POST"])
def food_new(request):
    """Make a food by hand: type its values in (saved as checked), or give only its name
    and basis and let brigit estimate the rest in the background (marked to check)."""
    estimate = request.POST.get("how") == "estimate"
    data = request.POST.copy() if request.method == "POST" else None
    if data is not None and estimate:
        for field in ("kcal", "protein_g", "carbs_g", "fat_g"):
            data[field] = data.get(field) or "0"
    form = FoodForm(
        data, initial={"basis": Food.Basis.PER_100G, "name": request.GET.get("name", "")}
    )
    if request.method == "POST" and form.is_valid():
        food = form.save(commit=False)
        food.is_estimate = estimate  # a new food has nothing logged with it to check
        food.save()
        if estimate:
            _queue_estimate(food, request.user)
            messages.success(request, f"Saved {food.name}. brigit is estimating its values.")
        else:
            messages.success(request, f"Saved {food.name}.")
        return redirect("meals:food", food.pk)
    return render(
        request,
        "meals/food_edit.html",
        {
            "is_new": True,
            "food": Food(),
            "saved": Food(),
            "form": form,
            "ring": ring(Nutrition()),
            "num_fields": ["kcal", "protein_g", "carbs_g", "fat_g", "fibre_g"],
        },
    )


@require_http_methods(["POST"])
def recipe_new(request):
    """Start a recipe by hand from the Recipes list: a name and how many servings it
    makes, then on to its edit page to add the ingredients."""
    name = " ".join((request.POST.get("name") or "").split())
    if not name:
        messages.error(request, "Give the recipe a name.")
        return redirect("meals:recipe_list")
    if services.find_food(name) is not None:
        messages.error(request, f"Something called {name} is already saved.")
        return redirect("meals:recipe_list")
    try:
        servings = float(request.POST.get("servings") or 0) or None
    except ValueError:
        servings = None
    recipe = Food.objects.create(
        name=name, is_recipe=True, recipe_servings=servings, basis=Food.Basis.PER_SERVING
    )
    return redirect("meals:recipe_edit", recipe.pk)


FOOD_PORTIONS = 3  # usual amounts offered as keys on the food page
FOOD_WEEKS = 12  # weeks in the food page's how-often chart
FOOD_HISTORY = 12  # rows in the food page's history sheet


def food_portions(food: Food, items) -> list[dict]:
    """The food's basis (100 g or one serving) then its most-used amounts from past
    meals, as keys that change the page's readouts. Grams round to 5 g."""
    basis = {"label": "100 g", "grams": 100.0, "servings": None, "uses": 0}
    if food.basis == Food.Basis.PER_SERVING:
        basis = {
            "label": food.serving_label or "1 serving",
            "grams": None,
            "servings": 1.0,
            "uses": 0,
        }
    counts: dict[tuple, dict] = {}
    for item in items:
        if item.grams is not None:
            g = max(5.0, round(item.grams / 5) * 5)
            key, p = ("g", g), {"label": f"{g:g} g", "grams": g, "servings": None}
        elif item.servings is not None:
            s = round(item.servings * 2) / 2 or 0.5
            label = f"{s:g} × {food.serving_label or 'serving'}"
            if s == 1 and food.serving_label:
                label = food.serving_label
            key, p = ("s", s), {"label": label, "grams": None, "servings": s}
        else:
            continue
        counts.setdefault(key, {**p, "uses": 0})["uses"] += 1
    usual = sorted(counts.values(), key=lambda p: -p["uses"])[:FOOD_PORTIONS]
    if food.basis == Food.Basis.PER_100G and food.serving_grams:
        g = food.serving_grams
        usual = [
            {
                "label": f"1 {food.serving_label or 'serving'}",
                "grams": g,
                "servings": None,
                "uses": counts.get(("g", max(5.0, round(g / 5) * 5)), {}).get("uses", 0),
            }
        ] + usual[: FOOD_PORTIONS - 1]
    portions = [basis] + [
        p for p in usual if (p["grams"], p["servings"]) != (basis["grams"], basis["servings"])
    ]
    for p in portions:
        try:
            p["n"] = food.nutrition_for(grams=p["grams"], servings=p["servings"])
        except ValueError:
            p["n"] = None
    return [p for p in portions if p["n"] is not None]


@require_GET
def food_view(request, pk: int):
    """One food: its values for a chosen portion (the basis or one of your usual
    amounts), how often you've had it, each time you had it, and for a recipe its
    ingredients. Editing and the all-foods list start from the side third."""
    food = get_object_or_404(Food, pk=pk)
    items = list(
        food.meal_items.select_related("meal", "dish").order_by("-meal__date", "-meal__time", "-id")
    )
    portions = food_portions(food, items)
    default = 1 if food.is_recipe and len(portions) > 1 else 0  # a recipe opens on one serving
    if food.is_recipe and len(portions) > 1:
        portions[1]["uses"] = food.dishes.count()
    try:
        chosen = min(max(int(request.GET.get("p", default)), 0), len(portions) - 1)
    except ValueError:
        chosen = default
    portion = portions[chosen]
    n = portion["n"]
    targets = nutrition_targets(request.user)

    today = days.today()
    start = today - timedelta(days=today.weekday()) - timedelta(weeks=FOOD_WEEKS - 1)
    weeks = [{"start": start + timedelta(weeks=i), "times": 0} for i in range(FOOD_WEEKS)]
    # A recipe counts the dishes made from it; a food, the meals it was in.
    dates = (
        [d.meal.date for d in services.dish_times(food)]
        if food.is_recipe
        else [i.meal.date for i in items]
    )
    for day in dates:
        if day >= start:
            weeks[(day - start).days // 7]["times"] += 1
    peak = max([w["times"] for w in weeks] + [1])
    for w in weeks:
        w["height"] = round(w["times"] * 82 / peak)  # headroom for the count above the bar

    history = []
    for item in items[:FOOD_HISTORY]:
        history.append(
            {"item": item, "meal": item.meal, "amount": item.amount_label(), "n": item.nutrition()}
        )

    times = []
    if food.is_recipe:
        for dish in services.dish_times(food)[:FOOD_HISTORY]:
            times.append(
                {
                    "dish": dish,
                    "meal": dish.meal,
                    "n": dish.nutrition(),
                    "diffs": len(services.dish_differences(dish)),
                    "portion": dish.portion,
                }
            )
    ingredients = []
    if food.is_recipe:
        for ri in food.ingredients.select_related("food"):
            try:
                rn = ri.food.nutrition_for(grams=ri.grams, servings=ri.servings)
            except ValueError:
                continue
            amount = f"{ri.grams:g} g" if ri.grams is not None else f"{ri.servings:g} ×"
            ingredients.append({"food": ri.food, "amount": amount, "n": rn, "bars": macro_bar(rn)})

    return render(
        request,
        "meals/food_view.html",
        {
            "food": food,
            "in_use": food_in_use(food),
            "ratings": list(food.ratings.all()[:12]) if food.is_recipe else [],
            "portions": portions,
            "chosen": chosen,
            "portion": portion,
            "n": n,
            "ring": ring(n),
            "digits": seven_seg(round(n.kcal), 4),
            "meters": [
                {
                    "key": "carbs",
                    "label": "carbs",
                    "value": n.carbs_g,
                    "digits": seven_seg(round(n.carbs_g), 3),
                },
                {
                    "key": "fat",
                    "label": "fat",
                    "value": n.fat_g,
                    "digits": seven_seg(round(n.fat_g), 3),
                },
                {
                    "key": "protein",
                    "label": "protein",
                    "value": n.protein_g,
                    "digits": seven_seg(round(n.protein_g), 3),
                },
            ],
            "share": [
                {
                    "key": key,
                    "value": value,
                    "unit": unit,
                    "pct": round(value * 100 / (targets[key] or 1)),
                    "w": min(100, round(value * 100 / (targets[key] or 1))),
                }
                for key, value, unit in (
                    ("kcal", n.kcal, ""),
                    ("carbs", n.carbs_g, "g"),
                    ("fat", n.fat_g, "g"),
                    ("protein", n.protein_g, "g"),
                )
            ],
            "kcal_share": round(n.kcal * 100 / (targets["kcal"] or 1)),
            "weeks": weeks,
            "times_total": len(dates),
            "times_12w": sum(w["times"] for w in weeks),
            "history": history,
            "ingredients": ingredients,
            "times": times,
        },
    )


@require_GET
def recipe_list(request):
    """Every recipe: servings, kcal a serving, times had and when last."""
    today = days.today()
    since = today - timedelta(weeks=FOOD_WEEKS)
    recipes = list(Food.objects.filter(is_recipe=True).prefetch_related("ingredients", "ratings"))
    for r in recipes:
        r.rating = next(iter(r.ratings.all()), None)
        dishes = services.dish_times(r)
        r.times = len(dishes)
        r.times_12w = sum(1 for d in dishes if d.meal.date >= since)
        r.last_had = dishes[0].meal.date if dishes else None
        r.n_ingredients = len(r.ingredients.all())
        try:
            r.per_serving = (
                r.nutrition_for(servings=1)
                if r.serving_grams or r.basis == Food.Basis.PER_SERVING
                else r.values
            )
        except ValueError:
            r.per_serving = r.values
        r.bars = macro_bar(r.per_serving)
    sort = request.GET.get("s") if request.GET.get("s") in ("had", "rating", "az") else "had"
    if sort == "rating":
        recipes.sort(
            key=lambda r: (-(r.rating.stars if r.rating else 0), -r.times_12w, r.name.lower())
        )
    elif sort == "az":
        recipes.sort(key=lambda r: r.name.lower())
    else:
        recipes.sort(key=lambda r: (-r.times_12w, -r.times, r.name.lower()))
    return render(request, "meals/recipe_list.html", {"recipes": recipes, "sort": sort})


@require_http_methods(["GET", "POST"])
def recipe_edit(request, pk: int):
    """Change a recipe's ingredients and amounts, servings and cooked weight. Its
    macros follow from those. Meals already logged keep their own copy."""
    recipe = get_object_or_404(Food, pk=pk, is_recipe=True)
    items = list(recipe.ingredients.select_related("food"))
    errors = []
    if request.method == "POST":

        def number(name):
            raw = (request.POST.get(name) or "").strip()
            if not raw:
                return None
            try:
                value = float(raw)
            except ValueError:
                errors.append(f"{name}: not a number")
                return None
            if value <= 0:
                errors.append(f"{name}: must be more than 0")
            return value

        servings = number("servings")
        cooked = number("cooked_grams")
        keep = []
        for item in items:
            if request.POST.get(f"remove-{item.pk}"):
                continue
            amount = number(f"amount-{item.pk}")
            if amount is None:
                errors.append(f"{item.food.name}: give an amount or remove it")
            keep.append((item, amount))
        new_food = request.POST.get("add_food")
        new_amount = number("add_amount")
        add = None
        if new_food:
            add = Food.objects.filter(pk=new_food).exclude(pk=recipe.pk).first()
            if add is None or new_amount is None:
                errors.append("New ingredient: pick a food and give an amount")
        if not keep and add is None:
            errors.append("A recipe needs at least one ingredient")
        if not errors:
            with transaction.atomic():
                for item, amount in keep:
                    if item.grams is not None:
                        item.grams = amount
                    else:
                        item.servings = amount
                    item.save()
                kept = {item.pk for item, _ in keep}
                recipe.ingredients.exclude(pk__in=kept).delete()
                if add is not None:
                    _add_ingredient(recipe, add, new_amount)
                recipe.recipe_servings = servings
                recipe.cooked_grams = cooked
                recipe.save()
                services.recompute_recipe(recipe)
                services.refresh_recipes_using(recipe)
            messages.success(request, f"Saved {recipe.name}.")
            return redirect("meals:food", recipe.pk)
    rows = []
    for item in items:
        try:
            n = item.food.nutrition_for(grams=item.grams, servings=item.servings)
        except ValueError:
            n = Nutrition()
        rows.append(
            {
                "item": item,
                "unit": "g" if item.grams is not None else "×",
                "amount": item.grams if item.grams is not None else item.servings,
                "n": n,
                "bars": macro_bar(n),
                "per_g": (n.kcal / item.grams) if item.grams else None,
            }
        )
    whole = Nutrition()
    for r in rows:
        whole = whole + r["n"]
    return render(
        request,
        "meals/recipe_edit.html",
        {
            "recipe": recipe,
            "rows": rows,
            "whole": whole,
            "ring": ring(whole),
            "errors": errors,
            "foods": Food.objects.filter(is_recipe=False).order_by("name"),
            "times": len(services.dish_times(recipe)),
        },
    )


def _add_ingredient(recipe: Food, food: Food, amount: float) -> None:
    """Add an amount of a food to a recipe: in servings for a food measured per serving,
    else grams (the unit the amount box shows). A food already in the recipe gets the
    amount added to its row rather than a second row."""
    unit = "servings" if food.basis == Food.Basis.PER_SERVING else "grams"
    row = recipe.ingredients.filter(food=food).first()
    if row is not None and getattr(row, unit) is not None:
        setattr(row, unit, getattr(row, unit) + amount)
        row.save(update_fields=[unit])
        return
    recipe.ingredients.create(food=food, **{unit: amount})


@require_http_methods(["POST"])
def dish_to_recipe(request, pk: int):
    """Make the dish's recipe match this time's version of it."""
    dish = get_object_or_404(Dish.objects.select_related("recipe", "meal"), pk=pk)
    try:
        recipe = services.match_recipe_to_dish(dish)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Updated the {recipe.name} recipe to match.")
    return redirect("meals:meal", dish.meal_id)


def _dialog_food(request) -> tuple[Food | None, str]:
    """Create a food from a New food dialog (recipe edit, meal edit, new meal): with
    values typed in (checked), or blank and marked to check while brigit estimates it
    in the background (the caller queues that, after its transaction). Returns
    (food, "") or (None, the problem)."""
    name = " ".join((request.POST.get("name") or "").split())

    def number(key):
        raw = (request.POST.get(key) or "").strip()
        if not raw:
            return 0.0
        try:
            return max(float(raw), 0.0)
        except ValueError:
            return None

    estimate = request.POST.get("how") == "estimate"
    values = {field: number(field) for field in ("kcal", "carbs_g", "fat_g", "protein_g")}
    if None in values.values() and not estimate:
        return None, "Every value must be a number (or leave it blank for 0)."
    if not name:
        return None, "Give the new food a name."
    if services.find_food(name) is not None:
        return None, f"{name} is already saved; pick it from the list."
    per_serving = request.POST.get("nf_basis") == "serving"
    food = Food(
        name=name,
        basis=Food.Basis.PER_SERVING if per_serving else Food.Basis.PER_100G,
        is_estimate=estimate,
    )
    if per_serving:
        food.serving_label = " ".join((request.POST.get("serving_label") or "").split())
    if not estimate:
        for field, value in values.items():
            setattr(food, field, value or 0.0)
    food.save()
    return food, ""


def _queue_estimate(food: Food, user) -> None:
    """Ask brigit for the values of a food saved blank (marked to check)."""
    from journal.queue import enqueue_entry

    basis = "per serving" if food.basis == Food.Basis.PER_SERVING else "per 100 g"
    enqueue_entry(
        f"Estimate the nutrition of {food.name} ({basis}) and save it as a food. "
        "It is already saved with blank values, so replace them.",
        user=user,
    )


@require_http_methods(["POST"])
def recipe_add_food(request, pk: int):
    """Create a new food from the recipe edit dialog and add it to the recipe."""
    recipe = get_object_or_404(Food, pk=pk, is_recipe=True)
    back = redirect("meals:recipe_edit", recipe.pk)
    raw = (request.POST.get("nf_amount") or "").strip()
    try:
        amount = float(raw) if raw else None
    except ValueError:
        amount = None
    if not amount or amount <= 0:
        messages.error(request, "Give the new food a name and an amount in this recipe.")
        return back
    with transaction.atomic():
        food, problem = _dialog_food(request)
        if food is None:
            messages.error(request, problem)
            return back
        per_serving = food.basis == Food.Basis.PER_SERVING
        recipe.ingredients.create(
            food=food,
            grams=None if per_serving else amount,
            servings=amount if per_serving else None,
        )
        services.recompute_recipe(recipe)
        services.refresh_recipes_using(recipe)
    if food.is_estimate:
        _queue_estimate(food, request.user)
        messages.success(request, f"Added {food.name}. brigit is estimating its values.")
    else:
        messages.success(request, f"Added {food.name}.")
    return back


@require_http_methods(["POST"])
def food_quick_new(request):
    """The New food dialog on the meal pages: make the food and hand it back as JSON,
    so the page drops it into the add row it was opened from."""
    with transaction.atomic():
        food, problem = _dialog_food(request)
    if food is None:
        return JsonResponse({"error": problem}, status=400)
    if food.is_estimate:
        _queue_estimate(food, request.user)
    return JsonResponse(_search_row(food))


def _search_row(food: Food) -> dict:
    """One food as the LCD search box lists it."""
    usual = services.usual_amount(food)
    per_serving = food.is_recipe or food.basis != Food.Basis.PER_100G
    try:  # one unit's worth (a gram, or a serving), so a meal page can total as you type
        one = food.nutrition_for(servings=1) if per_serving else food.nutrition_for(grams=1)
    except ValueError:
        one = Nutrition()
    return {
        "one": [
            round(one.kcal, 4),
            round(one.protein_g, 4),
            round(one.carbs_g, 4),
            round(one.fat_g, 4),
        ],
        "pk": food.pk,
        "name": food.name,
        "kcal": round(food.kcal),
        "per": "100 g" if food.basis == Food.Basis.PER_100G else (food.serving_label or "serving"),
        "est": food.is_estimate,
        "recipe": food.is_recipe,
        # The unit an amount of it is given in: recipes and per-serving foods in
        # servings, anything else in grams.
        "unit": "g" if food.basis == Food.Basis.PER_100G and not food.is_recipe else "\u00d7",
        "usual": round(usual, 2) if usual else None,
    }


@require_GET
def food_search(request):
    """Foods for the LCD search box: names containing every typed word, names that start
    with the text first, then the most used. Recipes only with ?recipes=1 (the meal
    pages); ?exclude=<pk> drops one."""
    q = request.GET.get("q", "").strip()
    foods = Food.objects.annotate(
        n_used=Count("meal_items", distinct=True)
        + Count("used_in", distinct=True)
        + Count("dishes", distinct=True)
    )
    if request.GET.get("recipes") != "1":
        foods = foods.filter(is_recipe=False)
    for word in q.split():
        foods = foods.filter(name__icontains=word)
    if request.GET.get("exclude", "").isdigit():
        foods = foods.exclude(pk=int(request.GET["exclude"]))
    low = q.lower()
    found = sorted(
        foods, key=lambda f: (not f.name.lower().startswith(low), -f.n_used, f.name.lower())
    )
    return JsonResponse(
        {
            "results": [_search_row(f) for f in found[:12]],
            "more": max(len(found) - 12, 0),
        }
    )


@require_http_methods(["POST"])
def recipe_rate(request, pk: int):
    """Rate a recipe 1 to 5 with optional notes, from its page or from a meal's dish.
    Every rating is kept; the newest counts."""
    recipe = get_object_or_404(Food, pk=pk, is_recipe=True)
    try:
        stars = int(request.POST.get("stars", ""))
    except ValueError:
        stars = 0
    if not 1 <= stars <= 5:
        messages.error(request, "Pick 1 to 5 stars.")
    else:
        dish = None
        if request.POST.get("dish", "").isdigit():
            dish = Dish.objects.filter(pk=int(request.POST["dish"]), recipe=recipe).first()
        RecipeRating.objects.create(
            recipe=recipe, stars=stars, notes=request.POST.get("notes", "").strip(), dish=dish
        )
        messages.success(request, f"Rated {recipe.name} {stars}/5.")
    back = safe_next(request, request.POST.get("next", ""))
    if back:
        return redirect(back)
    return redirect("meals:food", pk=recipe.pk)

"""Reading and writing meals. Tools, views and tests all go through these."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, time, timedelta

from django.db import transaction
from django.db.models import Count

from dagda import days
from trackers.meals.models import (
    NUTRIENTS,
    Dish,
    Food,
    Meal,
    MealItem,
    Nutrition,
    RecipeItem,
    normalise_name,
)


@dataclass
class FoodValues:
    """Nutrition the person or the model gave for a food."""

    basis: str = Food.Basis.PER_100G
    kcal: float = 0
    protein_g: float = 0
    carbs_g: float = 0
    fat_g: float = 0
    fibre_g: float | None = None  # None: not known
    serving_label: str = ""
    serving_grams: float | None = None
    raw: bool = False  # values are for the raw or dry food


@dataclass
class ItemData:
    food: str
    grams: float | None = None
    servings: float | None = None
    values: FoodValues | None = None  # only used if the food is new
    cooked_grams: float | None = None  # weight once cooked, when the amount is raw or dry
    estimate: bool = True
    dish: str | None = None  # the dish it is part of ("Rice bowl"); None: on its own


@dataclass
class MealTotals:
    meals: list[Meal] = field(default_factory=list)
    total: Nutrition = field(default_factory=Nutrition)


def find_food(name: str) -> Food | None:
    return Food.objects.filter(key=normalise_name(name)).first()


def save_food(name: str, values: FoodValues, *, estimate: bool) -> tuple[Food, bool]:
    """Create a food or replace its values. Returns (food, created)."""
    name = " ".join(name.split())
    if not name:
        raise ValueError("Food name is empty.")
    _check_values(name, values)
    food = find_food(name)
    created = food is None
    if created:
        food = Food(name=name)
    elif food.is_recipe:
        raise ValueError(f"{food.name} is a recipe; change its ingredients instead.")
    food.basis = values.basis
    food.serving_label = values.serving_label
    food.serving_grams = values.serving_grams
    for nutrient in NUTRIENTS:
        setattr(food, nutrient, getattr(values, nutrient) or 0)
    food.fibre_g = values.fibre_g  # keep "unknown" rather than 0
    food.is_raw = values.raw
    food.is_estimate = estimate
    if not created:
        check_measurable(food)
    food.save()
    return food, created


def check_measurable(food: Food) -> None:
    """Refuse a change to a food that leaves an amount already logged with it (in a
    meal or a recipe) impossible to measure, such as servings of a food that no
    longer has a serving weight. Without this, every page totalling them breaks."""
    rows = [*food.meal_items.select_related("meal"), *food.used_in.select_related("recipe")]
    for row in rows:
        try:
            food.nutrition_for(grams=row.grams, servings=row.servings)
        except ValueError as exc:
            where = (
                f"the recipe {row.recipe.name}"
                if isinstance(row, RecipeItem)
                else f"{row.meal} ({row.meal.date:%a %d %b})"
            )
            amount = f"{row.grams:g} g" if row.grams is not None else f"{row.servings:g} serving(s)"
            raise ValueError(
                f"{food.name} is logged as {amount} in {where}, which these values can't "
                f"measure: {exc} Keep a serving weight, or change that amount first."
            ) from exc


def _check_values(name: str, values: FoodValues) -> None:
    if values.basis not in Food.Basis.values:
        raise ValueError("basis must be 100g or serving.")
    for nutrient in NUTRIENTS:
        value = getattr(values, nutrient) or 0
        if value < 0:
            raise ValueError(f"{nutrient} for {name} cannot be negative.")
    if values.basis == Food.Basis.PER_100G and (values.kcal or 0) > 950:
        raise ValueError(f"{values.kcal} kcal per 100 g for {name} is impossible (fat is 900).")
    if values.serving_grams is not None and values.serving_grams <= 0:
        raise ValueError("serving_grams must be more than 0.")


def _resolve_food(item: ItemData) -> Food:
    food = find_food(item.food)
    if food is not None:
        return food
    if item.values is None:
        raise ValueError(
            f"{item.food} is not a known food. Give its nutrition in new_food "
            "(your best estimate is fine), or use a known food's exact name."
        )
    food, _ = save_food(item.food, item.values, estimate=item.estimate)
    return food


_LABEL_GRAMS = re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:g|grams?)\b", re.IGNORECASE)


def _pick_amount(food: Food, grams, servings) -> tuple[float | None, float | None]:
    """Settle an item's amount, forgiving the easy mistakes: no amount means one
    serving, and both amounts keep the one that suits how the food is measured."""
    if grams is not None and servings is not None:
        if food.basis == Food.Basis.PER_SERVING and not food.serving_grams:
            grams = None
        else:
            servings = None
    if grams is None and servings is None:
        servings = 1.0
    if grams is not None and food.basis == Food.Basis.PER_SERVING and not food.serving_grams:
        # "1 tablespoon (15g)" says what a serving weighs
        weight = _LABEL_GRAMS.search(food.serving_label or "")
        if weight and float(weight[1]):
            grams, servings = None, round(grams / float(weight[1]), 2)
    amount = grams if grams is not None else servings
    if amount <= 0:
        raise ValueError(f"The amount of {food.name} must be more than 0.")
    food.nutrition_for(grams=grams, servings=servings)  # raises if it cannot be measured
    return grams, servings


def _resolve_items(items: list[ItemData]) -> list[tuple[Food, float | None, float | None]]:
    """Resolve every item. The first problem stops it, so the model fixes one
    thing per round rather than juggling several at once."""
    resolved, missing = [], []
    for item in items:
        food = _resolve_food(item)
        weighed = food.basis == Food.Basis.PER_100G and not food.serving_grams
        if weighed and item.grams is None:
            missing.append((food, item.servings))
            continue
        grams, servings = _pick_amount(food, item.grams, item.servings)
        resolved.append((food, grams, servings))
    if missing:
        raise ValueError(_no_grams(missing))
    return resolved


def _no_grams(missing: list[tuple[Food, float | None]]) -> str:
    """What to send for foods that came without a weight. Just "give grams" wasn't enough:
    brigit thought it had, and sent the same call again (entries 6 and 101)."""
    food, servings = missing[0]
    names = ", ".join(food.name for food, _ in missing)
    sent = f"servings {servings:g}" if servings else "no amount"
    example = f'{{"food": "{food.name}", "grams": <weight in g>}}'
    return (
        f"These items came with no grams: {names}. {food.name} had {sent}, but it is saved per "
        f"100 g with no serving weight, so its item needs its own weight: {example}. If it is "
        'counted, not weighed (a pouch, a slice), save_food it with basis "serving" instead.'
    )


# When each main meal is usually eaten: [start, end) in hours. Outside these a
# meal is a snack. A stated meal whose time falls outside its window keeps no
# default time (e.g. "pizza for dinner" typed at 09:00).
MEAL_WINDOWS = {
    Meal.Type.BREAKFAST: (time(4), time(11)),
    Meal.Type.LUNCH: (time(11), time(15)),
    Meal.Type.DINNER: (time(17), time(22)),
}
# Looser windows for deciding whether the entry's time fits a chosen meal, so
# an early dinner or a late breakfast still gets the entry's time.
_FITS = {
    Meal.Type.BREAKFAST: (time(4), time(14)),
    Meal.Type.LUNCH: (time(10), time(17)),
    Meal.Type.DINNER: (time(15), time.max),
}
# Where a meal with no time sits on the day page.
_USUAL_TIME = {
    Meal.Type.BREAKFAST: time(8),
    Meal.Type.LUNCH: time(12, 30),
    Meal.Type.DINNER: time(19),
    Meal.Type.SNACK: time(23, 59),
}
# Snacks this close together are one snack.
SNACK_GAP = timedelta(minutes=30)
# Food whose meal was worked out from the time, eaten this long after (or
# before) that day's logged breakfast, lunch or dinner, is a snack instead.
MEAL_SPAN = timedelta(minutes=90)


def infer_meal_type(at: time | None) -> str:
    """Breakfast, lunch or dinner by the time of day, otherwise a snack."""
    if at is not None:
        for meal_type, (start, end) in MEAL_WINDOWS.items():
            # Breakfast can't come before the day starts: 04:30 with a 5am day is a
            # late snack on the night before, not tomorrow's breakfast.
            start = max(start, days.start_time())
            if start <= at < end:
                return meal_type
    return Meal.Type.SNACK


def time_fits(meal_type: str, at: time) -> bool:
    """Whether a meal of this type could have been eaten at this time."""
    if meal_type == Meal.Type.SNACK:
        return True
    start, end = _FITS[meal_type]
    if meal_type == Meal.Type.DINNER and at < days.start_time():
        return True  # a late dinner after midnight, before the day starts
    return start <= at <= end


def meal_sort_time(meal: Meal) -> tuple[bool, time]:
    """Where a meal sits in its day: by its time, with times after midnight (before
    the day starts) at the end."""
    return days.sort_key(meal.time or _USUAL_TIME[meal.meal_type])


def _minutes(at: time) -> int:
    """Minutes since the day started, so 23:50 and 00:10 are 20 minutes apart."""
    return (at.hour * 60 + at.minute - days.start_hour() * 60) % (24 * 60)


def _earlier(a: time, b: time) -> bool:
    """Whether a comes before b within a Dagda day."""
    return days.sort_key(a) < days.sort_key(b)


def find_open_meal(
    day: date, meal_type: str, user=None, *, at: time | None = None, source_entry=None
) -> Meal | None:
    """The meal new food joins. Breakfast, lunch and dinner happen once a day.
    Snacks can happen many times, so food joins a snack only when it is from the
    same entry or eaten within SNACK_GAP of it."""
    meals = Meal.objects.filter(date=day, meal_type=meal_type)
    if user is not None:
        meals = meals.filter(user=user)
    if meal_type != Meal.Type.SNACK:
        return meals.order_by("id").first()
    gap = SNACK_GAP.total_seconds() / 60
    for snack in meals.order_by("id"):
        if source_entry is not None and snack.source_entry_id == source_entry.pk:
            return snack
        if at and snack.time and abs(_minutes(at) - _minutes(snack.time)) <= gap:
            return snack
    return None


@transaction.atomic
def merge_into_open_meal(meal: Meal) -> Meal:
    """Breakfast, lunch and dinner happen once a day: if another meal of this type is
    already on this meal's day (after a change of day or type), move this one's dishes
    and foods into it and delete this one. Returns the meal that remains."""
    if meal.meal_type == Meal.Type.SNACK:
        return meal
    other = (
        Meal.objects.filter(date=meal.date, meal_type=meal.meal_type, user=meal.user)
        .exclude(pk=meal.pk)
        .order_by("id")
        .first()
    )
    if other is None:
        return meal
    meal.dishes.update(meal=other)
    meal.items.update(meal=other)
    changed = []
    if meal.notes:
        other.notes = f"{other.notes}\n{meal.notes}".strip()
        changed.append("notes")
    if meal.time and (other.time is None or _earlier(meal.time, other.time)):
        other.time = meal.time
        changed.append("time")
    if changed:
        other.save(update_fields=changed)
    meal.delete()
    return other


@transaction.atomic
def log_meal(
    *,
    day: date,
    meal_type: str | None,
    items: list[ItemData],
    at: time | None = None,
    notes: str = "",
    source_entry=None,
    user=None,
    away: bool = False,
) -> tuple[Meal, bool]:
    """Add items to the meal they belong to (see find_open_meal), creating it if
    needed. With no meal type, it is worked out from the time. Returns
    (meal, created)."""
    if not meal_type:
        meal_type = infer_meal_type(at)
        main = find_open_meal(day, meal_type, user) if meal_type != Meal.Type.SNACK else None
        span = MEAL_SPAN.total_seconds() / 60
        if main and main.time and at and abs(_minutes(at) - _minutes(main.time)) > span:
            meal_type = Meal.Type.SNACK
    if meal_type not in Meal.Type.values:
        raise ValueError("meal must be breakfast, lunch, dinner or snack.")
    if not items:
        raise ValueError("A meal needs at least one item.")
    for item in items:
        # Raw nutrition is only used when it was already saved (e.g. from a packet).
        if item.cooked_grams:
            saved = find_food(item.food)
            if saved is None or not saved.is_raw:
                problem = "is not saved" if saved is None else "is not saved as a raw or dry food"
                raise ValueError(
                    f"{item.food} {problem}, so log the cooked food instead, with grams and "
                    "no cooked_grams. A weight they typed is the cooked weight, unchanged, "
                    "unless they said raw or dry: only then work out what it weighs cooked."
                )
    resolved = _resolve_items(items)
    meal = find_open_meal(day, meal_type, user, at=at, source_entry=source_entry)
    created = meal is None
    if created:
        meal = Meal.objects.create(
            date=day,
            meal_type=meal_type,
            time=at,
            notes=notes,
            source_entry=source_entry,
            user=user,
            away=away,
        )
    else:
        changed = []
        if away and not meal.away:
            meal.away = True
            changed.append("away")
        if at and (meal.time is None or _earlier(at, meal.time)):
            meal.time = at
            changed.append("time")
        if notes:
            meal.notes = f"{meal.notes}\n{notes}".strip()
            changed.append("notes")
        if changed:
            meal.save(update_fields=changed)
    dishes: dict[str, Dish] = {}
    pairs = list(zip(resolved, items, strict=True))
    # Recipes first, so an extra food for the same dish ("Rice bowl" plus honey in it)
    # joins the recipe's dish instead of starting a second dish of that name.
    pairs.sort(key=lambda pair: not pair[0][0].is_recipe)
    for (food, grams, servings), item in pairs:
        if food.is_recipe:
            _add_recipe_dish(meal, food, grams, servings, item.dish, source_entry)
            continue
        dish = _dish(meal, item.dish, dishes) if item.dish else None
        MealItem.objects.create(
            meal=meal,
            dish=dish,
            food=food,
            grams=grams,
            servings=servings,
            cooked_grams=item.cooked_grams,
            source_entry=source_entry,
        )
    for dish in dishes.values():
        adopt_recipe(dish)
    return meal, created


def _dish(meal: Meal, name: str, made: dict[str, Dish]) -> Dish:
    """The dish of that name in the meal: more food for "Porridge" joins it."""
    name = " ".join(name.split())
    key = normalise_name(name)
    if key not in made:
        existing = [d for d in meal.dishes.all() if d.key == key]
        made[key] = existing[-1] if existing else Dish.objects.create(meal=meal, name=name)
    return made[key]


def recipe_share(recipe: Food, grams, servings) -> float:
    """How much of the whole recipe an amount of it is (0.25 for a quarter)."""
    whole_servings = recipe.recipe_servings or 1
    if servings is not None:
        return servings / whole_servings
    whole_grams = (recipe.serving_grams or 0) * whole_servings
    if not whole_grams:
        raise ValueError(f"{recipe.name} has no known weight; give servings.")
    return grams / whole_grams


def _add_recipe_dish(
    meal: Meal, recipe: Food, grams, servings, name: str | None, source_entry=None
) -> Dish:
    """Log a portion of a saved recipe as a dish with a copy of its ingredients,
    scaled to the portion. The copy is the meal's own: later changes to the
    recipe don't touch it, and it can be changed without touching the recipe."""
    share = recipe_share(recipe, grams, servings)
    dish = Dish.objects.create(meal=meal, name=name or recipe.name, recipe=recipe, portion=share)
    for ingredient in recipe.ingredients.select_related("food"):
        MealItem.objects.create(
            meal=meal,
            dish=dish,
            food=ingredient.food,
            grams=round(ingredient.grams * share, 1) if ingredient.grams is not None else None,
            servings=(
                round(ingredient.servings * share, 2) if ingredient.servings is not None else None
            ),
            source_entry=source_entry,
        )
    return dish


def add_to_meal(meal: Meal, food: Food, amount: float) -> None:
    """Add a food picked by hand to a meal. A recipe goes in as a dish with its
    ingredients copied (amount = servings of it); a food measured per serving takes
    servings, any other food grams."""
    if amount is None or amount <= 0:
        raise ValueError(f"Give an amount of {food.name} more than 0.")
    if food.is_recipe:
        _add_recipe_dish(meal, food, None, amount, None)
        return
    if food.basis == Food.Basis.PER_SERVING:
        grams, servings = None, amount
    else:
        grams, servings = amount, None
    food.nutrition_for(grams=grams, servings=servings)  # raises if it cannot be measured
    MealItem.objects.create(meal=meal, food=food, grams=grams, servings=servings)


def usual_amount(food: Food) -> float | None:
    """The amount of a food last logged, in the unit it is added in (servings for
    recipes and per-serving foods, else grams), to prefill a hand-made meal."""
    if food.is_recipe:
        dish = Dish.objects.filter(recipe=food).order_by("-meal__date", "-id").first()
        whole = food.recipe_servings or 1
        return round(dish.portion * whole, 2) if dish and dish.portion else 1.0
    item = (
        MealItem.objects.filter(food=food, dish__isnull=True).order_by("-meal__date", "-id").first()
        or MealItem.objects.filter(food=food).order_by("-meal__date", "-id").first()
    )
    if item is None:
        return 1.0 if food.basis == Food.Basis.PER_SERVING else None
    if food.basis == Food.Basis.PER_SERVING:
        return item.servings or 1.0
    return item.grams


@transaction.atomic
def save_recipe(
    name: str,
    ingredients: list[ItemData],
    *,
    servings: float | None = None,
    cooked_grams: float | None = None,
) -> tuple[Food, bool]:
    """Create or replace a recipe: a food whose values come from its ingredients."""
    name = " ".join(name.split())
    if not ingredients:
        raise ValueError("A recipe needs at least one ingredient.")
    recipe = find_food(name)
    created = recipe is None
    if recipe is not None and not recipe.is_recipe and recipe.meal_items.exists():
        raise ValueError(f"{recipe.name} is already a plain food; use another name.")
    recipe = recipe or Food(name=name)
    recipe.is_recipe = True
    recipe.recipe_servings = servings
    recipe.cooked_grams = cooked_grams
    recipe.save()
    recipe.ingredients.all().delete()
    for food, grams, servings in _resolve_items(ingredients):
        if food.pk == recipe.pk:
            raise ValueError("A recipe cannot contain itself.")
        RecipeItem.objects.create(recipe=recipe, food=food, grams=grams, servings=servings)
    recompute_recipe(recipe)
    return recipe, created


def meal_ingredients(meal: Meal, dish: str | None = None) -> list[ItemData]:
    """What a logged meal (or one dish of it) was made of, as recipe ingredients."""
    items = list(meal.items.select_related("food", "dish"))
    if dish and dish.strip():
        key = normalise_name(dish)
        items = [i for i in items if i.dish and i.dish.key == key]
        if not items:
            names = ", ".join(d.name for d in meal.dishes.all()) or "none"
            raise ValueError(f"{dish} is not a dish in that meal. Its dishes: {names}.")
    return [ItemData(food=i.food.name, grams=i.grams, servings=i.servings) for i in items]


def recompute_recipe(recipe: Food) -> None:
    """Set a recipe's values from its ingredients.

    With a known total weight (cooked, or the sum of the ingredients), the recipe
    is per 100 g and a serving is total / servings. Otherwise it is per serving.
    """
    items = list(recipe.ingredients.select_related("food"))
    total = Nutrition()
    for item in items:
        total = total + item.nutrition()
    weights = [item.weight() for item in items]
    weight = recipe.cooked_grams or (sum(weights) if None not in weights else None)
    servings = recipe.recipe_servings or 1
    if weight:
        values = total.scaled(100 / weight)
        recipe.basis = Food.Basis.PER_100G
        recipe.serving_grams = weight / servings
    else:
        values = total.scaled(1 / servings)
        recipe.basis = Food.Basis.PER_SERVING
        recipe.serving_grams = None
    recipe.serving_label = "serving" if servings != 1 else "whole recipe"
    for nutrient in NUTRIENTS:
        setattr(recipe, nutrient, round(getattr(values, nutrient), 2))
    if any(item.food.fibre_g is None for item in items):
        recipe.fibre_g = None  # not known for every ingredient
    recipe.is_estimate = total.estimated
    recipe.save()


def refresh_recipes_using(food: Food, _seen=None) -> None:
    """After a food changes, recompute every recipe that uses it (and theirs)."""
    seen = _seen or set()
    for recipe in Food.objects.filter(ingredients__food=food).distinct():
        if recipe.pk in seen:
            continue
        seen.add(recipe.pk)
        recompute_recipe(recipe)
        refresh_recipes_using(recipe, seen)


def meals_between(start: date, end: date) -> list[Meal]:
    return list(
        Meal.objects.filter(date__gte=start, date__lte=end)
        .prefetch_related("items__food", "dishes")
        .order_by("date", "time", "id")
    )


def day_totals(day: date) -> MealTotals:
    meals = meals_between(day, day)
    total = Nutrition()
    for meal in meals:
        total = total + meal.nutrition()
    meals.sort(key=lambda m: (meal_sort_time(m), m.id))
    return MealTotals(meals=meals, total=total)


def _told(item: MealItem) -> str:
    """An item for brigit, with the food's exact name when the label shortens it: "270 g
    cooked (108 g raw) pasta" is the food "pasta (dry)", and "pasta" isn't found."""
    exact = item.food.name
    return str(item) if item.display_name == exact else f"{item} [food: {exact}]"


def describe_meal(meal: Meal) -> str:
    parts = []
    for group in meal.groups():
        if group.dish is None:
            item = group.items[0]
            parts.append(f"{_told(item)} ({item.nutrition().label()})")
        else:
            foods = ", ".join(_told(item) for item in group.items)
            parts.append(f"{group.dish.name} [{foods}] ({group.nutrition().label()})")
    notes = f" ({meal.notes})" if meal.notes else ""
    return f"[id {meal.pk}] {meal}{notes}: {'; '.join(parts)}. Total {meal.nutrition().label()}"


def recent_dishes(today: date, name: str, *, days: int = 90, limit: int = 3) -> list[str]:
    """Earlier versions of a dish, newest first, e.g.
    "Rice bowl (Wed 02 Dec): 200 g rice, 150 g chicken breast"."""
    key = normalise_name(name)
    dishes = (
        Dish.objects.filter(meal__date__gte=today - timedelta(days=days - 1), meal__date__lte=today)
        .select_related("meal")
        .prefetch_related("items__food")
        .order_by("-meal__date", "-id")
    )
    lines = []
    for dish in dishes:
        if key in dish.key:
            foods = ", ".join(str(item) for item in dish.items.all())
            lines.append(f"{dish.name} ({dish.meal.date:%a %d %b}): {foods}")
            if len(lines) == limit:
                break
    return lines


def find_meals(
    today: date, *, on: date | None = None, days: int = 3, food: str | None = None
) -> list[Meal]:
    start, end = (on, on) if on else (today - timedelta(days=days - 1), today)
    meals = meals_between(start, end)
    if food:
        key = normalise_name(food)
        # Match a food, a dish's name, or (for meals logged before dishes) the notes.
        meals = [
            m
            for m in meals
            if key in normalise_name(m.notes)
            or any(key in d.key for d in m.dishes.all())
            or any(key in i.food.key for i in m.items.all())
        ]
    return meals


def remove_item(meal: Meal, food_name: str, dish: str | None = None) -> bool:
    """Remove a food from a meal. Returns True if the meal became empty and was deleted."""
    item = _item(meal, food_name, dish)
    parent = item.dish
    item.delete()
    if parent is not None and not parent.items.exists():
        parent.delete()
    return _drop_if_empty(meal)


def remove_dish(meal: Meal, name: str) -> bool:
    """Remove a whole dish. Returns True if the meal became empty and was deleted."""
    key = normalise_name(name)
    dishes = [d for d in meal.dishes.all() if d.key == key]
    if not dishes:
        names = ", ".join(d.name for d in meal.dishes.all()) or "none"
        raise ValueError(f"{name} is not a dish in that meal. Its dishes: {names}.")
    dishes[-1].delete()
    return _drop_if_empty(meal)


def _drop_if_empty(meal: Meal) -> bool:
    if not meal.items.exists():
        meal.delete()
        return True
    return False


def set_item_amount(
    meal: Meal,
    food_name: str,
    *,
    grams=None,
    servings=None,
    cooked_grams=None,
    dish=None,
    to_dish: str | None = None,
) -> MealItem:
    """Change an item's amount, and/or move it into another dish (to_dish), or
    out of its dish to stand on its own (to_dish "")."""
    item = _item(meal, food_name, dish)
    if grams is None and servings is None and cooked_grams is None and to_dish is None:
        raise ValueError(f"Give the new amount of {item.food.name} in grams or servings.")
    if grams is not None or servings is not None:
        item.grams, item.servings = _pick_amount(item.food, grams, servings)
    if cooked_grams is not None:
        item.cooked_grams = cooked_grams
    old_dish = item.dish
    if to_dish is not None:
        item.dish = _dish(meal, to_dish, {}) if to_dish.strip() else None
    item.save(update_fields=["grams", "servings", "cooked_grams", "dish"])
    if old_dish is not None and old_dish != item.dish and not old_dish.items.exists():
        old_dish.delete()
    return item


def rename_dish(meal: Meal, name: str, new_name: str) -> Dish:
    key = normalise_name(name)
    dishes = [d for d in meal.dishes.all() if d.key == key]
    if not dishes:
        names = ", ".join(d.name for d in meal.dishes.all()) or "none"
        raise ValueError(f"{name} is not a dish in that meal. Its dishes: {names}.")
    new_name = " ".join(new_name.split())
    if not new_name:
        raise ValueError("The new dish name is empty.")
    dish = dishes[-1]
    dish.name = new_name
    dish.save(update_fields=["name"])
    return dish


def recent_amounts(today: date, food: str, *, days: int = 90, limit: int = 3) -> list[str]:
    """Amounts of a food eaten before, newest first, e.g. "250 g Pasta (Tue 01 Dec)"."""
    key = normalise_name(food)
    items = (
        MealItem.objects.filter(
            food__key__contains=key,
            meal__date__gte=today - timedelta(days=days - 1),
            meal__date__lte=today,
        )
        .select_related("food", "meal")
        .order_by("-meal__date", "-id")
    )
    lines, seen = [], set()
    for item in items:
        text = str(item)
        if text not in seen:
            seen.add(text)
            lines.append(f"{text} ({item.meal.date:%a %d %b})")
            if len(lines) == limit:
                break
    return lines


def _item(meal: Meal, food_name: str, dish: str | None = None) -> MealItem:
    key = normalise_name(food_name)
    items = list(meal.items.filter(food__key=key).select_related("dish", "food"))
    if dish is not None and not dish.strip():
        items = [i for i in items if i.dish is None]  # "" is on its own
        dish = None
    elif dish is not None:
        dish_key = normalise_name(dish)
        elsewhere = [i for i in items if not (i.dish and i.dish.key == dish_key)]
        if items and len(elsewhere) == len(items):
            place = elsewhere[0].dish.name if elsewhere[0].dish else ""
            raise ValueError(
                f"{items[0].food.name} is in that meal, but not in a dish called {dish}: "
                + (f"it is in {place}." if place else "it is on its own, so leave dish out.")
            )
        items = [i for i in items if i.dish and i.dish.key == dish_key]
    if not items:
        names = ", ".join(i.food.name for i in meal.items.select_related("food"))
        where = f" {dish}" if dish else " that meal"
        raise ValueError(f"{food_name} is not in{where}. It has: {names}.")
    if len({i.dish_id for i in items}) == 1:
        return items[-1]  # logged twice in the same place: the later one
    if len(items) > 1 and dish is None:
        places = ", ".join(i.dish.name if i.dish else "on its own" for i in items)
        raise ValueError(f"{items[0].food.name} is in more than one place ({places}); give dish.")
    return items[0]


def known_foods(limit: int = 40) -> list[Food]:
    return list(Food.objects.annotate(n=Count("meal_items")).order_by("-n", "name")[:limit])


def entry_meals(entry) -> list[tuple[Meal, list[MealItem]]]:
    """The meals an entry added food to, with the items it added."""
    found: dict[int, tuple[Meal, list[MealItem]]] = {}
    items = MealItem.objects.filter(source_entry=entry).select_related("meal", "food", "dish")
    for item in items:
        found.setdefault(item.meal_id, (item.meal, []))[1].append(item)
    return list(found.values())


def undo_entry(entry) -> int:
    """Remove every item the entry added, then any dish or meal left empty.
    Returns how many items were removed."""
    return _remove_items(MealItem.objects.filter(source_entry=entry))


def undo_job(job) -> int:
    """Remove the items one task added (a stopped task), then anything left empty."""
    return _remove_items(MealItem.objects.filter(source_job=job))


def claim_records(entry, job) -> None:
    MealItem.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)


@transaction.atomic
def _remove_items(items) -> int:
    meals = set(items.values_list("meal_id", flat=True))
    removed, _ = items.delete()
    Dish.objects.filter(meal_id__in=meals, items__isnull=True).delete()
    Meal.objects.filter(id__in=meals, items__isnull=True).delete()
    return removed


DIFF_TOLERANCE = 0.1  # amounts within 10% of the recipe's count as the same


def dish_differences(dish: Dish) -> list[dict]:
    """How this time's dish differs from its recipe, scaled to the portion eaten:
    each ingredient whose amount changed, was added, or was left out. Empty when
    the dish has no recipe or matches it."""
    recipe = dish.recipe
    if recipe is None or not recipe.is_recipe:
        return []
    share = dish.portion or 1
    expected: dict[int, dict] = {}
    for ri in recipe.ingredients.select_related("food"):
        g = ri.grams * share if ri.grams is not None else None
        s = ri.servings * share if ri.servings is not None else None
        expected[ri.food_id] = {"food": ri.food, "grams": g, "servings": s}
    had: dict[int, dict] = {}
    for item in dish.items.select_related("food"):
        row = had.setdefault(item.food_id, {"food": item.food, "grams": None, "servings": None})
        for unit in ("grams", "servings"):
            value = getattr(item, unit)
            if value is not None:
                row[unit] = (row[unit] or 0) + value
    out = []
    for food_id, e in expected.items():
        h = had.get(food_id)
        if h is None:
            out.append({"kind": "missing", "food": e["food"], "recipe": e, "dish": None})
            continue
        unit = "grams" if e["grams"] is not None and h["grams"] is not None else "servings"
        want, got = e[unit], h[unit]
        if want and got is not None and abs(got - want) / want > DIFF_TOLERANCE:
            out.append(
                {"kind": "changed", "food": e["food"], "unit": unit, "recipe": want, "dish": got}
            )
    for food_id, h in had.items():
        if food_id not in expected:
            out.append({"kind": "added", "food": h["food"], "recipe": None, "dish": h})
    return out


def dish_times(recipe: Food) -> list[Dish]:
    """Every time a recipe was eaten, newest first."""
    return list(recipe.dishes.select_related("meal").order_by("-meal__date", "-meal__time", "-id"))


def find_recipes(name: str, limit: int = 5) -> list[Food]:
    """Saved recipes whose name has every word of name, best match first: the
    exact name, then names starting with it, then the rest by name."""
    words = normalise_name(name).split()
    recipes = Food.objects.filter(is_recipe=True)
    for word in words:
        recipes = recipes.filter(key__contains=word)
    key = " ".join(words)
    found = sorted(recipes, key=lambda r: (r.key != key, not r.key.startswith(key), r.name))
    return found[:limit]


def recipe_variants(recipe: Food, today: date, *, days: int = 90, limit: int = 2) -> list[str]:
    """Earlier times the recipe was eaten differently from how it is written,
    newest first and each different version once, e.g.
    "Rice bowl (Wed 02 Dec): 300 g rice, 150 g chicken breast"."""
    dishes = (
        recipe.dishes.filter(
            meal__date__gte=today - timedelta(days=days - 1), meal__date__lte=today
        )
        .select_related("meal")
        .prefetch_related("items__food")
        .order_by("-meal__date", "-id")
    )
    lines, seen = [], set()
    for dish in dishes:
        if not dish_differences(dish):
            continue
        foods = ", ".join(str(item) for item in dish.items.all())
        if foods in seen:
            continue
        seen.add(foods)
        lines.append(f"{dish.name} ({dish.meal.date:%a %d %b}): {foods}")
        if len(lines) == limit:
            break
    return lines


def recipe_names(limit: int = 40) -> list[str]:
    """Saved recipes, most eaten first."""
    recipes = Food.objects.filter(is_recipe=True).annotate(n=Count("dishes"))
    return [r.name for r in recipes.order_by("-n", "name")[:limit]]


@transaction.atomic
def adopt_recipe(dish: Dish) -> Food | None:
    """Every dish is a version of a recipe. A dish logged by name (not from a
    recipe) joins the saved recipe of that name. With none saved, the second time
    a dish of that name is logged it becomes one: a recipe is made from this
    time's ingredients and both dishes join it. A one-off dish stays loose. A dish
    logged by name counts as one whole recipe (one serving): how it differs, a
    bigger bowl say, shows against the recipe."""
    if dish.recipe_id:
        return dish.recipe
    recipe = Food.objects.filter(key=dish.key).first()
    if recipe is not None and not recipe.is_recipe:
        return None  # a plain food already has the name
    if recipe is None:
        earlier = [
            d
            for d in Dish.objects.filter(recipe__isnull=True).exclude(pk=dish.pk)
            if d.key == dish.key
        ]
        if not earlier:
            return None
        recipe = Food.objects.create(name=dish.name, is_recipe=True, recipe_servings=1)
        for item in dish.items.all():
            RecipeItem.objects.create(
                recipe=recipe, food=item.food, grams=item.grams, servings=item.servings
            )
        recompute_recipe(recipe)
        for d in earlier:
            d.recipe, d.portion = recipe, 1.0
            d.save(update_fields=["recipe", "portion"])
    dish.recipe, dish.portion = recipe, 1.0
    dish.save(update_fields=["recipe", "portion"])
    return recipe


@transaction.atomic
def match_recipe_to_dish(dish: Dish) -> Food:
    """Make a dish's recipe match what went into this dish, scaled back up from
    the portion eaten. Past meals keep their own copies."""
    recipe = dish.recipe
    if recipe is None:
        raise ValueError("This dish has no recipe.")
    share = dish.portion or 1
    recipe.ingredients.all().delete()
    combined: dict[int, list] = {}
    for item in dish.items.select_related("food"):
        row = combined.setdefault(item.food_id, [item.food, None, None])
        if item.grams is not None:
            row[1] = (row[1] or 0) + item.grams / share
        elif item.servings is not None:
            row[2] = (row[2] or 0) + item.servings / share
    for food, grams, servings in combined.values():
        if food.pk == recipe.pk:
            continue
        RecipeItem.objects.create(
            recipe=recipe,
            food=food,
            grams=round(grams, 1) if grams is not None else None,
            servings=round(servings, 2) if servings is not None and grams is None else None,
        )
    recompute_recipe(recipe)
    refresh_recipes_using(recipe)
    return recipe

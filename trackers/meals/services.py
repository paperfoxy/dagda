"""Reading and writing meals. Tools, views and tests all go through these."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time, timedelta

from django.db import transaction
from django.db.models import Count

from trackers.meals.models import (
    NUTRIENTS,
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


@dataclass
class ItemData:
    food: str
    grams: float | None = None
    servings: float | None = None
    values: FoodValues | None = None  # only used if the food is new
    cooked_grams: float | None = None  # weight once cooked, when the amount is raw or dry
    estimate: bool = True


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
    food.is_estimate = estimate
    food.save()
    return food, created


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
    amount = grams if grams is not None else servings
    if amount <= 0:
        raise ValueError(f"The amount of {food.name} must be more than 0.")
    food.nutrition_for(grams=grams, servings=servings)  # raises if it cannot be measured
    return grams, servings


def _resolve_items(items: list[ItemData]) -> list[tuple[Food, float | None, float | None]]:
    """Resolve every item. The first problem stops it, so the model fixes one
    thing per round rather than juggling several at once."""
    resolved = []
    for item in items:
        food = _resolve_food(item)
        grams, servings = _pick_amount(food, item.grams, item.servings)
        resolved.append((food, grams, servings))
    return resolved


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
            if start <= at < end:
                return meal_type
    return Meal.Type.SNACK


def time_fits(meal_type: str, at: time) -> bool:
    """Whether a meal of this type could have been eaten at this time."""
    if meal_type == Meal.Type.SNACK:
        return True
    start, end = _FITS[meal_type]
    return start <= at <= end


def meal_sort_time(meal: Meal) -> time:
    return meal.time or _USUAL_TIME[meal.meal_type]


def _minutes(at: time) -> int:
    return at.hour * 60 + at.minute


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
def log_meal(
    *,
    day: date,
    meal_type: str | None,
    items: list[ItemData],
    at: time | None = None,
    notes: str = "",
    source_entry=None,
    user=None,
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
        )
    else:
        changed = []
        if at and (meal.time is None or at < meal.time):
            meal.time = at
            changed.append("time")
        if notes:
            meal.notes = f"{meal.notes}\n{notes}".strip()
            changed.append("notes")
        if changed:
            meal.save(update_fields=changed)
    MealItem.objects.bulk_create(
        MealItem(
            meal=meal, food=food, grams=grams, servings=servings, cooked_grams=item.cooked_grams
        )
        for (food, grams, servings), item in zip(resolved, items, strict=True)
    )
    return meal, created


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
        .prefetch_related("items__food")
        .order_by("date", "time", "id")
    )


def day_totals(day: date) -> MealTotals:
    meals = meals_between(day, day)
    total = Nutrition()
    for meal in meals:
        total = total + meal.nutrition()
    meals.sort(key=lambda m: (meal_sort_time(m), m.id))
    return MealTotals(meals=meals, total=total)


def describe_meal(meal: Meal) -> str:
    items = "; ".join(f"{item} ({item.nutrition().label()})" for item in meal.items.all())
    notes = f" ({meal.notes})" if meal.notes else ""
    return f"[id {meal.pk}] {meal}{notes}: {items}. Total {meal.nutrition().label()}"


def find_meals(
    today: date, *, on: date | None = None, days: int = 3, food: str | None = None
) -> list[Meal]:
    start, end = (on, on) if on else (today - timedelta(days=days - 1), today)
    meals = meals_between(start, end)
    if food:
        key = normalise_name(food)
        # A dish logged as its ingredients is found by the name in its notes.
        meals = [
            m
            for m in meals
            if key in normalise_name(m.notes) or any(key in i.food.key for i in m.items.all())
        ]
    return meals


def remove_item(meal: Meal, food_name: str) -> bool:
    """Remove a food from a meal. Returns True if the meal became empty and was deleted."""
    item = _item(meal, food_name)
    item.delete()
    if not meal.items.exists():
        meal.delete()
        return True
    return False


def set_item_amount(
    meal: Meal, food_name: str, *, grams=None, servings=None, cooked_grams=None
) -> MealItem:
    item = _item(meal, food_name)
    if grams is None and servings is None and cooked_grams is None:
        raise ValueError(f"Give the new amount of {item.food.name} in grams or servings.")
    if grams is not None or servings is not None:
        item.grams, item.servings = _pick_amount(item.food, grams, servings)
    if cooked_grams is not None:
        item.cooked_grams = cooked_grams
    item.save(update_fields=["grams", "servings", "cooked_grams"])
    return item


def _item(meal: Meal, food_name: str) -> MealItem:
    key = normalise_name(food_name)
    item = meal.items.filter(food__key=key).first()
    if item is None:
        names = ", ".join(i.food.name for i in meal.items.select_related("food"))
        raise ValueError(f"{food_name} is not in that meal. It has: {names}.")
    return item


def known_foods(limit: int = 40) -> list[Food]:
    return list(Food.objects.annotate(n=Count("meal_items")).order_by("-n", "name")[:limit])

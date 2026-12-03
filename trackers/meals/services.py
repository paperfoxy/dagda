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
    fibre_g: float = 0
    serving_label: str = ""
    serving_grams: float | None = None


@dataclass
class ItemData:
    food: str
    grams: float | None = None
    servings: float | None = None
    values: FoodValues | None = None  # only used if the food is new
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
    """Resolve every item, collecting all problems so the model can fix them in
    one go rather than one per round."""
    resolved, problems = [], []
    for item in items:
        try:
            food = _resolve_food(item)
            grams, servings = _pick_amount(food, item.grams, item.servings)
        except ValueError as exc:
            problems.append(f"{item.food}: {exc}")
            continue
        resolved.append((food, grams, servings))
    if problems:
        if len(problems) == 1:
            raise ValueError(problems[0])
        raise ValueError(
            "Nothing was saved. Fix these and call again with all the items: "
            + " | ".join(problems)
        )
    return resolved


def find_open_meal(day: date, meal_type: str, user=None) -> Meal | None:
    meals = Meal.objects.filter(date=day, meal_type=meal_type)
    if user is not None:
        meals = meals.filter(user=user)
    return meals.order_by("id").first()


@transaction.atomic
def log_meal(
    *,
    day: date,
    meal_type: str,
    items: list[ItemData],
    at: time | None = None,
    notes: str = "",
    source_entry=None,
    user=None,
) -> tuple[Meal, bool]:
    """Add items to that day's meal of this type (breakfast, lunch...), creating it
    if needed. Returns (meal, created)."""
    if meal_type not in Meal.Type.values:
        raise ValueError("meal must be breakfast, lunch, dinner or snack.")
    if not items:
        raise ValueError("A meal needs at least one item.")
    resolved = _resolve_items(items)
    meal = find_open_meal(day, meal_type, user)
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
        MealItem(meal=meal, food=food, grams=grams, servings=servings)
        for food, grams, servings in resolved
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
    order = list(Meal.Type.values)
    meals.sort(key=lambda m: (order.index(m.meal_type), m.time or time.min, m.id))
    return MealTotals(meals=meals, total=total)


def describe_meal(meal: Meal) -> str:
    items = "; ".join(f"{item} ({item.nutrition().label()})" for item in meal.items.all())
    return f"[id {meal.pk}] {meal}: {items}. Total {meal.nutrition().label()}"


def find_meals(
    today: date, *, on: date | None = None, days: int = 3, food: str | None = None
) -> list[Meal]:
    start, end = (on, on) if on else (today - timedelta(days=days - 1), today)
    meals = meals_between(start, end)
    if food:
        key = normalise_name(food)
        meals = [m for m in meals if any(key in i.food.key for i in m.items.all())]
    return meals


def remove_item(meal: Meal, food_name: str) -> bool:
    """Remove a food from a meal. Returns True if the meal became empty and was deleted."""
    item = _item(meal, food_name)
    item.delete()
    if not meal.items.exists():
        meal.delete()
        return True
    return False


def set_item_amount(meal: Meal, food_name: str, *, grams=None, servings=None) -> MealItem:
    item = _item(meal, food_name)
    if grams is None and servings is None:
        raise ValueError(f"Give the new amount of {item.food.name} in grams or servings.")
    grams, servings = _pick_amount(item.food, grams, servings)
    item.grams, item.servings = grams, servings
    item.save(update_fields=["grams", "servings"])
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

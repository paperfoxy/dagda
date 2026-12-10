"""Meals and cooking move stock (Phase 8.2, Ben's 9 Dec answer to question 3).

- A meal takes its stocked foods out of stock, unless it was eaten away from home.
- Cooking a batch ("made a pot of chilli, 4 portions") takes the ingredients out and
  puts the portions in, as the stock item for its recipe (cook_batch).
- A later dish of that recipe takes portions out instead of its ingredients again, while
  portions were in stock at the time of the meal.

A meal's moves belong to the meal (Move.meal) and are rebuilt whenever the meal, a dish
or an item changes (signals below), so edits, deletes and undo keep stock in step.
"""

from __future__ import annotations

from datetime import time

from django.db import transaction
from django.db.models.signals import post_delete, post_save

from agent.registry import registry
from dagda import days
from trackers.stock import services
from trackers.stock.models import Batch, Move, StockItem

PORTION = "portion"
FRIDGE_DAYS = 3  # cooked portions keep about three days in the fridge


def enabled() -> bool:
    return registry.get("stock") is not None


def stock_amount(item: StockItem, food, grams, servings) -> float | None:
    """An amount of a food in the stock item's unit, or None when it can't be told
    (no weight for a per-serving food kept in grams, say)."""
    if item.unit == StockItem.Unit.COUNT:
        if servings is not None:
            return servings
        if grams is not None and food.serving_grams:
            return grams / food.serving_grams
        return None
    if grams is not None:
        return grams
    if servings is not None and food.serving_grams:
        return servings * food.serving_grams
    return None


def _items_by_food(food_ids) -> dict[int, StockItem]:
    found = {}
    for item in StockItem.objects.filter(food_id__in=food_ids).order_by("id"):
        found.setdefault(item.food_id, item)
    return found


def meal_time(meal):
    return days.at_on(meal.date, meal.time or time(12, 0))


def sync_meal(meal_id: int) -> None:
    """Rebuild the stock moves of one meal from its dishes and items."""
    from trackers.meals.models import Meal

    Move.objects.filter(meal_id=meal_id).delete()
    meal = Meal.objects.filter(pk=meal_id).first()
    if meal is None or meal.away or not enabled():
        return
    at = meal_time(meal)
    items = list(meal.items.select_related("food", "dish__recipe"))
    dishes = {i.dish_id: i.dish for i in items if i.dish_id}
    recipes = [d.recipe_id for d in dishes.values() if d.recipe_id]
    stocked = _items_by_food({i.food_id for i in items} | set(recipes))
    moves = []
    from_batch: set[int] = set()
    for dish in dishes.values():
        batch_item = stocked.get(dish.recipe_id) if dish.recipe_id else None
        if batch_item is None:
            continue
        # Portions in stock just before this meal (this meal's own moves are gone).
        if services.levels([batch_item], before=at).get(batch_item.pk, 0) <= 0:
            continue
        portions = (dish.portion or 1) * (dish.recipe.recipe_servings or 1)
        moves.append(Move(item=batch_item, kind=Move.Kind.USED, amount=round(portions, 2)))
        from_batch.add(dish.pk)
    for meal_item in items:
        if meal_item.dish_id in from_batch:
            continue
        item = stocked.get(meal_item.food_id)
        if item is None:
            continue
        amount = stock_amount(item, meal_item.food, meal_item.grams, meal_item.servings)
        if amount:
            moves.append(Move(item=item, kind=Move.Kind.USED, amount=round(amount, 2)))
    for move in moves:
        move.meal, move.at, move.user = meal, at, meal.user
    Move.objects.bulk_create(moves)


def batch_item(recipe) -> StockItem:
    """The stock item that holds a recipe's cooked portions."""
    item = StockItem.objects.filter(food=recipe).first()
    if item:
        return item
    name = recipe.name
    if services.find(name) is not None:
        name = f"{name} (cooked)"
    return StockItem.objects.create(
        name=name,
        kind=StockItem.Kind.FOOD,
        unit=StockItem.Unit.COUNT,
        pack_label=PORTION,
        food=recipe,
        shelf_days=FRIDGE_DAYS,
    )


@transaction.atomic
def cook(recipe, ingredients, portions: float, at, *, entry=None) -> Batch:
    """A batch: each stocked ingredient out, the portions in. `ingredients` is a list
    of (food, grams, servings)."""
    batch = Batch.objects.create(
        recipe=recipe,
        portions=portions,
        at=at,
        source_entry=entry if entry is not None and entry.pk else None,
    )
    user = entry.user if entry is not None else None
    stocked = _items_by_food({food.pk for food, _, _ in ingredients})
    moves = []
    for food, grams, servings in ingredients:
        item = stocked.get(food.pk)
        amount = stock_amount(item, food, grams, servings) if item else None
        if amount:
            moves.append(Move(item=item, kind=Move.Kind.USED, amount=round(amount, 2)))
    moves.append(Move(item=batch_item(recipe), kind=Move.Kind.MADE, amount=portions))
    for move in moves:
        move.batch, move.at, move.user = batch, at, user
        move.source_entry = batch.source_entry
    Move.objects.bulk_create(moves)
    # Meals already logged after the batch may now eat from it.
    from trackers.meals.models import Meal

    later = Meal.objects.filter(dishes__recipe=recipe, date__gte=days.day_of(at)).distinct()
    for meal in later:
        sync_meal(meal.pk)
    return batch


# -- Keeping meals in step ------------------------------------------------------------


def _changed(sender, instance, **kwargs):
    """A meal, dish or item changed: rebuild that meal's moves once the change is
    saved. A deleted meal's moves go with it (Move.meal cascades)."""
    meal_id = instance.pk if sender.__name__ == "Meal" else instance.meal_id
    if meal_id is not None:
        transaction.on_commit(lambda: sync_meal(meal_id))


def connect() -> None:
    from trackers.meals.models import Dish, Meal, MealItem

    for model in (Meal, Dish, MealItem):
        post_save.connect(_changed, sender=model, dispatch_uid=f"stock-sync-{model.__name__}")
        if model is not Meal:
            post_delete.connect(
                _changed, sender=model, dispatch_uid=f"stock-unsync-{model.__name__}"
            )

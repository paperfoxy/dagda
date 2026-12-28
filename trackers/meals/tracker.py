from __future__ import annotations

import json
import re
from datetime import date, time, timedelta
from typing import Literal

from django.urls import reverse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent import spoken
from agent.amounts import _answers, _entry_text, asked_enough, gave_numbers
from agent.contract import EntryRecord, Tool, ToolContext, ToolResult, Tracker, Widget
from agent.dates import resolve_date
from agent.prompts import DATE_WORDS, TIME_WORDS
from dagda import days
from journal.revisions import keep
from trackers.meals import services
from trackers.meals.models import Food, Meal, MealItem

MealType = Literal["breakfast", "lunch", "dinner", "snack"]


def _parse_time(value: str | None) -> time | None:
    if not value:
        return None
    if not re.fullmatch(r"\d{1,2}:\d{2}", value):
        raise ValueError("time must look like 07:30")
    hours, minutes = (int(p) for p in value.split(":"))
    if hours > 23 or minutes > 59:
        raise ValueError("time is not a real time of day.")
    return time(hours, minutes)


class NutritionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    basis: Literal["100g", "serving"] = Field(
        description='"100g" for foods weighed in grams, "serving" for countable things. '
        "Every value below is for that amount: 100 g, or one serving"
    )
    kcal: float = Field(ge=0, description="Per 100 g or per serving (see basis), not the portion")
    protein_g: float = Field(ge=0)
    carbs_g: float = Field(ge=0)
    fat_g: float = Field(ge=0)
    fibre_g: float | None = Field(default=None, ge=0, description="Only if known")
    serving_label: str = Field(default="", description='What one serving is, e.g. "1 egg"')
    serving_grams: float | None = Field(
        default=None, gt=0, description="Weight of one serving in grams, if known"
    )
    raw: bool = Field(
        default=False,
        description="True if these values are for the raw or dry food (a packet of dry pasta)",
    )

    def to_values(self) -> services.FoodValues:
        return services.FoodValues(**self.model_dump())


class ItemArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    food: str = Field(min_length=1, description="Food name; use a known food's exact name")
    grams: float | None = Field(default=None, gt=0, description="Amount in grams (or ml)")
    servings: float | None = Field(default=None, gt=0, description="Amount in servings")
    new_food: NutritionArgs | None = Field(
        default=None,
        description="Only for a food that is not known yet: its nutrition. An estimate is "
        "fine for plain food and dishes from a local takeaway, cafe or restaurant; for "
        "branded food only if the person chose the estimate",
    )

    @model_validator(mode="before")
    @classmethod
    def _gather_flat_nutrition(cls, data):
        # A common slip: nutrition fields put on the item itself instead of in
        # new_food. Move them rather than spend a round on the error.
        if isinstance(data, dict) and data.get("new_food") is None:
            flat = {k: data[k] for k in NutritionArgs.model_fields if k in data}
            if "kcal" in flat:
                data = {k: v for k, v in data.items() if k not in flat}
                data["new_food"] = flat
        return data

    def to_item(self) -> services.ItemData:
        return services.ItemData(
            food=self.food,
            grams=self.grams,
            servings=self.servings,
            values=self.new_food.to_values() if self.new_food else None,
            cooked_grams=getattr(self, "cooked_grams", None),
            dish=getattr(self, "dish", None),
        )


class MealItemArgs(ItemArgs):
    cooked_grams: float | None = Field(
        default=None,
        gt=0,
        description="Only when logging a food saved as raw or dry: the weight once cooked",
    )
    dish: str | None = Field(
        default=None,
        description='The mixed dish it is an ingredient of, e.g. "Rice bowl"; items with the '
        "same dish are grouped. Never the meal, the place or the date. Leave out for foods "
        "eaten side by side",
    )


class LogMealArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str = Field(default="today", description=DATE_WORDS)
    meal: MealType | None = Field(
        default=None,
        description="Which meal, judged from what was eaten and when. Leave out only if unsure",
    )
    time: str | None = Field(
        default=None,
        description=f"{TIME_WORDS}. Leave out unless the person says when they ate",
    )
    items: list[MealItemArgs] = Field(min_length=1)
    notes: str = Field(default="", description="Anything else the person said about it")
    away: bool = Field(
        default=False,
        description="Eaten out, a takeaway, or at someone else's house (not from home)",
    )


class SaveFoodArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    nutrition: NutritionArgs
    from_person: bool = Field(
        default=False,
        description="True if the person gave these numbers (e.g. from a label), "
        "false if they are your estimate",
    )


class SaveRecipeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    ingredients: list[ItemArgs] | None = Field(
        default=None, description="Every ingredient with its amount, as weighed"
    )
    from_meal: int | None = Field(
        default=None,
        description="Instead of ingredients: the id of a logged meal to copy exactly",
    )
    dish: str | None = Field(
        default=None, description="With from_meal: only this dish, not the whole meal"
    )
    servings: float | None = Field(
        default=None, gt=0, description="How many servings the whole recipe makes"
    )
    cooked_grams: float | None = Field(
        default=None, gt=0, description="Weight of the finished dish, if known"
    )


class CookBatchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, description='The dish, e.g. "Chilli"; a saved recipe\'s name')
    portions: float | None = Field(
        default=None,
        gt=0,
        le=100,
        description="How many portions it made. Leave out to use the saved recipe's servings",
    )
    ingredients: list[ItemArgs] | None = Field(
        default=None,
        description="What went in, with amounts. Leave out to use the saved recipe as written",
    )
    date: str = Field(default="today", description=DATE_WORDS)
    time: str | None = Field(default=None, description=f"{TIME_WORDS}. Leave out unless said")


class FindMealsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str | None = Field(default=None, description=f"Only this day: {DATE_WORDS}")
    days: int = Field(
        default=3, ge=1, le=90, description="Look back this many days (ignored with date)"
    )
    food: str | None = Field(default=None, description="Only meals containing this food")


class FindRecipesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, description="All or part of the dish's name")


class FindFoodsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, description="All or part of the food's name")


class MealIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meal_id: int = Field(description="The id from find_meals")


class UpdateMealArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meal_id: int = Field(description="The id from find_meals")
    meal: MealType | None = Field(default=None, description="New meal type")
    date: str | None = Field(default=None, description=f"New day: {DATE_WORDS}")
    time: str | None = Field(default=None, description=f'New time: {TIME_WORDS}, or "" to clear it')
    notes: str | None = Field(default=None, description="New notes, replacing the old ones")


class ChangeItemArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meal_id: int = Field(description="The id from find_meals")
    food: str = Field(min_length=1, description="Food name as find_meals shows it")
    grams: float | None = Field(default=None, gt=0, description="New amount in grams")
    servings: float | None = Field(default=None, gt=0, description="New amount in servings")
    cooked_grams: float | None = Field(
        default=None, gt=0, description="New weight once cooked, for a raw or dry amount"
    )
    dish: str | None = Field(
        default=None, description="The dish it is in, when find_meals shows it in one"
    )
    to_dish: str | None = Field(
        default=None,
        description='Move it into this dish (made if needed), or "" to have it on its own',
    )


class RemoveItemArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meal_id: int = Field(description="The id from find_meals")
    food: str = Field(min_length=1, description="Food name as find_meals shows it")
    dish: str | None = Field(
        default=None, description="The dish it is in, when find_meals shows it in one"
    )


class RemoveDishArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meal_id: int = Field(description="The id from find_meals")
    dish: str = Field(min_length=1, description="Dish name as find_meals shows it")


class RenameDishArgs(RemoveDishArgs):
    new_name: str = Field(min_length=1, description="The dish's new name")


def _get_meal(meal_id: int) -> Meal:
    meal = Meal.objects.filter(pk=meal_id).first()
    if meal is None:
        raise ValueError(f"No meal has id {meal_id}. Use find_meals to get the id.")
    return meal


def _food_line(food: Food) -> str:
    serving = ""
    if food.basis == Food.Basis.PER_100G and food.serving_grams:
        serving = f"; 1 serving = {food.serving_grams:g} g"
    raw = " raw or dry" if food.is_raw else ""
    flag = " (estimate)" if food.is_estimate else ""
    label = food.values.label().lstrip("~")
    return f"{food.name}: {label} {food.basis_label()}{raw}{serving}{flag}"


def _recipe_line(recipe: Food) -> str:
    """A recipe as written, for a question's choices, e.g.
    "Rice bowl (makes 1 serving): 200 g rice, 150 g chicken"."""
    parts = []
    for item in recipe.ingredients.select_related("food"):
        amount = f"{item.grams:g} g" if item.grams is not None else f"{item.servings:g} x"
        parts.append(f"{amount} {item.food.name.lower()}")
    makes = recipe.recipe_servings or 1
    return f"{recipe.name} (makes {makes:g} serving{'s' if makes != 1 else ''}): {', '.join(parts)}"


def _is_clock(number: str) -> bool:
    """Four digits that read as a time: "lunch 1400 cheese scone" (entry 123)."""
    return len(number) == 4 and int(number[:2]) < 24 and int(number[2:]) < 60


# What a number just before one of these says about a food: grams for a weight, and
# nothing at all for a time, a date, a length of time or energy ("7 pm banana").
_WEIGHED = {"g": 1, "gram": 1, "grams": 1, "ml": 1, "mls": 1, "kg": 1000, "kilo": 1000}
_NOT_COUNTED = re.compile(
    r"(?:am|pm|o|ish|min|mins|minutes?|hrs?|hours?|days?|weeks?|months?|years?|kcals?|cals?"
    r"|calories|percent|jan|feb|mar|apr|may|june?|july?|aug|sept?|oct|nov|dec|january|february"
    r"|march|april|august|september|october|november|december)",
    re.IGNORECASE,
)


def _typed_amounts(ctx: ToolContext, foods: list[str]) -> dict[str, tuple[str, float]]:
    """How much of each food they typed: ("servings", 2) for sausage in "80g broccoli,
    2 sausages", ("grams", 300) for "300 g rice". A number goes to the food it fits best:
    in "3 smoked pork ribs, a portion of smoked pork belly" the 3 is the ribs' (entry 134).
    A time is not an amount: "at 8 had a banana"."""
    if ctx.entry is None:
        return {}
    said = spoken.digits(" ".join([_entry_text(ctx), *_answers(ctx)]))
    best: dict[int, tuple] = {}  # where a number is: (how well it fits, food, amount)
    for food in foods:
        words = [w.removesuffix("s") for w in re.findall(r"[^\W\d_]{3,}", food)]
        for rank, word in enumerate(reversed(words)):  # the last is usually the thing itself
            # up to three words between: "2 cloves of garlic", "3 smoked pork belly wings"
            near = (
                rf"(?<![\d.:])(?<!\bat )(\d+(?:\.\d+)?)\s+(?:x\s+)?((?:[^\W\d_]+\s+){{0,3}}?)"
                rf"{re.escape(word)}"
            )
            for match in re.finditer(near, said, re.IGNORECASE):
                between = match[2].lower().split()
                if _is_clock(match[1]) or (between and _NOT_COUNTED.fullmatch(between[0])):
                    continue
                per = _WEIGHED.get(between[0]) if between else None
                amount = ("grams", float(match[1]) * per) if per else ("servings", float(match[1]))
                fit = (rank, len(between))
                if match.start() not in best or fit < best[match.start()][0]:
                    best[match.start()] = (fit, food, amount)
                break
            else:
                continue
            break
    return {food: amount for _, food, amount in best.values()}


_DATED = re.compile(
    r"\b20\d\d\b|\b\d{1,2}(?:st|nd|rd|th)? (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)",
    re.IGNORECASE,
)


def _tidy_items(ctx: ToolContext, args: LogMealArgs) -> None:
    """Put right two slips that cost brigit a round each time: leaving out the nutrition it
    gave in a call that was refused, and naming the whole meal ("Fish dinner 3 May 2026")
    as if it were a dish, which would become a recipe."""
    refused = ctx.job.tool_calls.filter(tool="log_meal", ok=False) if ctx.job else []
    sent = {}
    for call in refused:  # oldest first, so the latest wins
        items = call.arguments.get("items") if isinstance(call.arguments, dict) else None
        for old in items if isinstance(items, list) else []:
            if isinstance(old, dict) and old.get("new_food"):
                sent[str(old.get("food")).casefold()] = old["new_food"]
    for item in args.items:
        if item.dish and _DATED.search(item.dish):
            item.dish = None
        given = sent.get(item.food.casefold())
        if item.new_food is None and given and services.find_food(item.food) is None:
            try:
                item.new_food = NutritionArgs.model_validate(given)
            except ValueError:
                continue


def _usual_amounts(ctx: ToolContext, args: LogMealArgs, typed: dict) -> str:
    """What to say when a food went in as one with no amount typed, but was always more
    before: "bacon on a roll" is their usual two rashers (entry 103)."""
    if ctx.entry is None:
        return ""
    text = _entry_text(ctx)
    found = []
    for item in args.items:
        if item.grams is not None or item.servings not in (None, 1) or item.food in typed:
            continue
        food = services.find_food(item.food)
        last_word = re.findall(r"[^\W\d_]+", item.food)[-1:]
        if food is None or (
            last_word
            and re.search(rf"\ban? (?:\w+ ){{0,2}}{last_word[0].removesuffix('s')}", text, re.I)
        ):
            continue
        before = list(
            MealItem.objects.filter(food=food, meal__date__gte=ctx.today - timedelta(days=90))
            .exclude(source_entry=ctx.entry)
            .select_related("food", "meal")
            .order_by("-meal__date", "-id")[:5]
        )
        if before and all(b.servings and b.servings != 1 for b in before):
            found.append(f"{before[0]} ({before[0].meal.date:%a %d %b})")
    if not found:
        return ""
    return (
        f". They gave no amount for these, and last time it was {'; '.join(found)}. If this "
        "was most likely the same, change it to that with change_item."
    )


ONE = ("servings", 1)


def _log_meal(ctx: ToolContext, args: LogMealArgs) -> ToolResult:
    _tidy_items(ctx, args)
    typed = _typed_amounts(ctx, [item.food for item in args.items])
    for item in args.items:
        # With no amount an item counts as one, so "2 sausages" was saved as 1 (entry 6).
        unit, count = typed.get(item.food, ("", 0))
        if item.grams is None and item.servings is None and count and (unit, count) != ONE:
            example = json.dumps({"food": item.food, unit: count}, ensure_ascii=False)
            return ToolResult(
                False,
                f"{item.food} came with no amount, which counts as one, but they typed "
                f"{count:g}{' g' if unit == 'grams' else ''}. Say how much in that item, like "
                f"{example}, and send the rest as it was.",
            )
    guessed = [item.food for item in args.items if item.grams is not None]
    if guessed and not gave_numbers(ctx) and not asked_enough(ctx):
        return ToolResult(
            False,
            f"The person gave no amount for {guessed[0]}, so its weight would be a guess. "
            "Call ask_user for the portion (and what was in it, for a dish), or use "
            "servings 1 for a whole item like a banana.",
        )
    # "today" means the day the entry was typed (Dagda's day, which may start at 5am),
    # even if the job runs after midnight.
    entered = ctx.entered_at
    day = resolve_date(args.date, ctx.today)
    at = _parse_time(args.time)
    if at is not None and days.at_on(day, at) > entered + timedelta(minutes=15):
        return ToolResult(
            False,
            f"{at:%H:%M} on {day:%a %d %b} is still to come, so this wasn't eaten then. If "
            "that time belongs to something else in the message, leave time out. If the meal "
            "is only planned, don't log it: say so.",
        )
    if at is None:
        # Unless told otherwise, the food was eaten when the entry was typed,
        # as long as that fits the day and the meal named.
        if day == ctx.today and (
            args.meal is None or services.time_fits(args.meal, entered.time())
        ):
            at = entered.time().replace(second=0, microsecond=0)
    meal, created = services.log_meal(
        day=day,
        meal_type=args.meal,
        items=[item.to_item() for item in args.items],
        at=at,
        notes=args.notes,
        source_entry=ctx.entry,
        user=ctx.entry.user if ctx.entry else None,
        away=args.away,
    )
    verb = "Logged" if created else "Added to"
    usual = _usual_amounts(ctx, args, typed)
    return ToolResult(True, f"{verb} {services.describe_meal(meal)}{usual}", {"meal_id": meal.pk})


_PER_100 = re.compile(r"100\s*(?:g|ml|grams?|mls?)\b|(?:\bper\s*|/\s*)100\b", re.IGNORECASE)


def _not_per_100(ctx: ToolContext, args: SaveFoodArgs) -> bool:
    """Whether brigit is about to save a portion's label as if it were per 100 g ("one
    portion: 620 kcal" once became 620 kcal per 100 g, Ben's log)."""
    if ctx.entry is None or not args.from_person or args.nutrition.basis != "100g":
        return False
    return not _PER_100.search(" ".join([_entry_text(ctx), *_answers(ctx)]))


def _save_food(ctx: ToolContext, args: SaveFoodArgs) -> ToolResult:
    if _not_per_100(ctx, args):
        return ToolResult(
            False,
            "The person never said these values are per 100 g, so they are for what they "
            'ate: a portion, a pack or one item. Save them unchanged with basis "serving" '
            "and a serving_label. If the values are for more than one item (2 sausages), "
            "make that the serving.",
        )
    food, created = services.save_food(
        args.name, args.nutrition.to_values(), estimate=not args.from_person
    )
    services.refresh_recipes_using(food)
    verb = "Added" if created else "Updated"
    return ToolResult(True, f"{verb} {_food_line(food)}")


def _save_recipe(ctx: ToolContext, args: SaveRecipeArgs) -> ToolResult:
    if args.from_meal is not None:
        ingredients = services.meal_ingredients(_get_meal(args.from_meal), args.dish)
    else:
        ingredients = [item.to_item() for item in args.ingredients or []]
    recipe, created = services.save_recipe(
        args.name,
        ingredients,
        servings=args.servings,
        cooked_grams=args.cooked_grams,
    )
    services.refresh_recipes_using(recipe)
    verb = "Saved recipe" if created else "Updated recipe"
    return ToolResult(True, f"{verb} {_food_line(recipe)}")


def _cook_batch(ctx: ToolContext, args: CookBatchArgs) -> ToolResult:
    from trackers.stock import meal_sync

    weighed = [i.food for i in args.ingredients or [] if i.grams is not None]
    if (weighed or args.portions is not None) and not gave_numbers(ctx):
        what = f"the amount of {weighed[0]}" if weighed else "how many portions"
        return ToolResult(
            False, f"The person didn't give {what}, so it would be a guess. Call ask_user."
        )
    recipe = services.find_food(args.name)
    recipe = recipe if recipe is not None and recipe.is_recipe else None
    note = ""
    if args.ingredients:
        items = [item.to_item() for item in args.ingredients]
        if recipe is None:
            recipe, _ = services.save_recipe(args.name, items, servings=args.portions)
            note = " Saved it as a recipe."
        ingredients = services._resolve_items(items)
    elif recipe is not None:
        ingredients = [
            (i.food, i.grams, i.servings) for i in recipe.ingredients.select_related("food")
        ]
    else:
        return ToolResult(
            False,
            f"No saved recipe called {args.name!r}. Give its ingredients, or call ask_user "
            "what went in it and how much.",
        )
    portions = args.portions or recipe.recipe_servings
    if not portions:
        return ToolResult(False, "Call ask_user how many portions it made.")
    if not meal_sync.enabled():
        return ToolResult(True, f"Stock is switched off, so only the recipe was kept.{note}")
    day = resolve_date(args.date, ctx.today)
    at = _parse_time(args.time)
    if at is not None:
        when = days.at_on(day, at)
    elif day == ctx.today:
        when = ctx.entered_at.replace(second=0, microsecond=0)
    else:
        when = days.at_on(day, time(18, 0))
    meal_sync.cook(recipe, ingredients, portions, when, entry=ctx.entry)
    return ToolResult(
        True,
        f"Cooked {recipe.name}: {portions:g} portions into stock, its ingredients out.{note}",
    )


def _find_meals(ctx: ToolContext, args: FindMealsArgs) -> ToolResult:
    on = resolve_date(args.date, ctx.today) if args.date else None
    meals = services.find_meals(ctx.today, on=on, days=args.days, food=args.food)
    # With a name, also say whether a saved food or recipe has it, so one call
    # answers "is this known, and how much did I have before?".
    saved = _matching_foods(args.food) if args.food else []
    data = {"saved_foods": [_food_line(f) for f in saved]} if saved else {}
    recipes = [_recipe_line(f) for f in saved if f.is_recipe]
    if recipes:
        data["saved_recipes"] = recipes
    if args.food:
        earlier = services.recent_dishes(ctx.today, args.food, days=args.days)
        if earlier:
            data["earlier_dishes"] = earlier
        amounts = services.recent_amounts(ctx.today, args.food, days=args.days)
        if amounts:
            data["earlier_amounts"] = amounts
    if not meals:
        when = f"on {on:%a %d %b %Y}" if on else f"in the last {args.days} days"
        known = (
            ""
            if not args.food
            else (" It is a saved food." if saved else " No saved food or recipe has that name.")
        )
        return ToolResult(True, f"No meals {when}.{known}", data)
    dates = sorted({m.date for m in meals})
    totals = [f"{d:%a %d %b}: {services.day_totals(d).total.label()}" for d in dates]
    data.update(meals=[services.describe_meal(m) for m in meals], day_totals=totals)
    return ToolResult(True, f"{len(meals)} meal(s).", data)


def _find_recipes(ctx: ToolContext, args: FindRecipesArgs) -> ToolResult:
    recipes = services.find_recipes(args.name)
    if not recipes:
        return ToolResult(
            True,
            f"No saved recipe matches {args.name!r}. Call find_meals with it and days 90 "
            "for earlier versions of the dish.",
        )
    data = {
        "recipes": [
            {
                "recipe": _recipe_line(r),
                "nutrition": _food_line(r),
                "earlier_versions": services.recipe_variants(r, ctx.today),
            }
            for r in recipes
        ]
    }
    return ToolResult(True, f"{len(recipes)} saved recipe(s).", data)


def _matching_foods(name: str) -> list[Food]:
    """Foods whose name has every word of name, in any order ("chicken breast cooked"
    finds "Cooked chicken breast"), like find_recipes."""
    foods = Food.objects.all()
    for word in name.lower().split():
        foods = foods.filter(key__contains=word)
    return list(foods.order_by("name")[:15])


def _find_foods(ctx: ToolContext, args: FindFoodsArgs) -> ToolResult:
    foods = _matching_foods(args.name)
    if not foods:
        return ToolResult(True, f"No foods match {args.name!r}.")
    return ToolResult(True, f"{len(foods)} food(s).", {"foods": [_food_line(f) for f in foods]})


def _keep_meal(ctx: ToolContext, meal: Meal, verb: str) -> None:
    """The meal with its dishes and foods, to put back on undo (review 5, Q4)."""
    keep(
        ctx,
        meal,
        meal.dishes.all(),
        meal.items.all(),
        label=f"{verb}: {services.describe_meal(meal)}",
    )


def _delete_meal(ctx: ToolContext, args: MealIdArgs) -> ToolResult:
    meal = _get_meal(args.meal_id)
    description = services.describe_meal(meal)
    _keep_meal(ctx, meal, "Deleted")
    meal.delete()
    return ToolResult(True, f"Deleted {description}", {"meal_id": args.meal_id})


def _update_meal(ctx: ToolContext, args: UpdateMealArgs) -> ToolResult:
    meal = _get_meal(args.meal_id)
    _keep_meal(ctx, meal, "Changed")
    if args.meal:
        meal.meal_type = args.meal
    if args.date:
        meal.date = resolve_date(args.date, ctx.today)
    if args.time is not None:
        meal.time = _parse_time(args.time)  # "" clears it
    if args.notes is not None:
        meal.notes = args.notes
    meal.save()
    # A breakfast moved onto a day that already has one joins it (one a day).
    meal = services.merge_into_open_meal(meal)
    return ToolResult(True, f"Updated {services.describe_meal(meal)}", {"meal_id": meal.pk})


def _change_item(ctx: ToolContext, args: ChangeItemArgs) -> ToolResult:
    meal = _get_meal(args.meal_id)
    _keep_meal(ctx, meal, "Changed")
    services.set_item_amount(
        meal,
        args.food,
        grams=args.grams,
        servings=args.servings,
        cooked_grams=args.cooked_grams,
        dish=args.dish,
        to_dish=args.to_dish,
    )
    return ToolResult(True, f"Changed {services.describe_meal(meal)}", {"meal_id": meal.pk})


def _remove_item(ctx: ToolContext, args: RemoveItemArgs) -> ToolResult:
    meal = _get_meal(args.meal_id)
    _keep_meal(ctx, meal, f"Removed {args.food} from")
    if services.remove_item(meal, args.food, args.dish):
        return ToolResult(True, f"Removed {args.food}; the meal was empty, so it was deleted.")
    return ToolResult(True, f"Removed {args.food}. Now: {services.describe_meal(meal)}")


def _rename_dish(ctx: ToolContext, args: RenameDishArgs) -> ToolResult:
    meal = _get_meal(args.meal_id)
    _keep_meal(ctx, meal, f"Renamed {args.dish} in")
    services.rename_dish(meal, args.dish, args.new_name)
    return ToolResult(True, f"Renamed. Now: {services.describe_meal(meal)}", {"meal_id": meal.pk})


def _remove_dish(ctx: ToolContext, args: RemoveDishArgs) -> ToolResult:
    meal = _get_meal(args.meal_id)
    _keep_meal(ctx, meal, f"Removed {args.dish} from")
    if services.remove_dish(meal, args.dish):
        return ToolResult(True, f"Removed {args.dish}; the meal was empty, so it was deleted.")
    return ToolResult(True, f"Removed {args.dish}. Now: {services.describe_meal(meal)}")


class MealsTracker(Tracker):
    slug = "meals"
    name = "Meals"
    version = "0.38.4"
    note_amounts = True
    menu_url = "meals:today"
    icon = "fork-knife"
    dashboard_order = 10  # first card, on the left
    description = (
        "Food and drink: meals, snacks, foods' nutrition and recipes. Not plain water "
        "(the water tracker has it)."
    )
    words = r"breakfasts?|brunch|lunch|dinner|supper|snack(?:s|ed)?|ate|eaten|recipes?"
    analyse_hint = (
        "one task per meal (breakfast, lunch, dinner or snack) with all its foods; "
        "a food's nutrition or a recipe is its own task."
    )
    guidance = """Meals rules:
- Meals are found by id: find_meals shows each one as [id N]. Foods are found by name.
- A dish is shown as its name with its foods in brackets: "Rice bowl [200 g rice, \
150 g chicken breast]". Other foods in a meal were eaten on their own.
- Nutrition is shown as "520 kcal, P 30 g, C 60 g, F 15 g" (protein, carbs, fat). \
A leading ~ means part of it is an estimate."""
    change_guidance = """
Order of work for food eaten:
1. A dish, or anything that could be one ("rice bowl", "stir fry", "my overnight \
oats"): call find_recipes with its name first.
2. No saved recipe: call find_meals with the dish name and days 90 for earlier versions.
3. Single foods: use a known food (find_foods finds others).
4. Call ask_user for anything missing (see Amounts and asking).
5. Then log_meal.

Dishes and recipes:
- "Saved recipes" in the tracker context lists every saved recipe.
- If a saved recipe matches and the person does not say it was the usual or give \
amounts ("had a rice bowl"), still ask: call ask_user whether it was the recipe or \
different, e.g. "Was the rice bowl your usual (200 g rice, 150 g chicken), or \
different?". Choices: the recipe as written (its ingredients and amounts from \
find_recipes), then up to 2 of its earlier_versions. If they pick the recipe, said it \
was the usual, or answer "Use your best estimate", log the recipe by name with \
servings 1 (or the portion they said). If they pick an earlier version or describe \
what was in it, log each ingredient with dish set to the recipe's name.
- A saved recipe is logged like any food, by its name: servings for a portion of it, \
or grams if you know the weight. It becomes a dish with its ingredients copied in, so \
a change for this time ("extra berries") is made to that dish, never to the recipe.
- Only when find_recipes finds no recipe: a mixed dish that is not a known food \
("rice bowl", "stir fry", "salad", "sandwich", "curry", "wrap") is not one food: never \
save it as a new food with guessed nutrition. Call ask_user for what was in it and \
roughly how much, e.g. "What was in the rice bowl, and roughly how much of each?". For \
choices, offer up to 3 of the earlier_dishes from find_meals, written like "200 g \
rice, 150 g chicken, 80 g broccoli". Then log each \
ingredient as its own item, following the rules here, with dish set to the dish name \
("Rice bowl"). If the answer is "Use your best estimate", log a typical version as \
separate ingredients (e.g. rice, a protein, vegetables) with estimated amounts and the \
dish name, never one food named after the dish.
- Cooking a batch to eat over several meals ("made a pot of chilli, 4 portions", \
"batch cooked curry for the week"): call cook_batch with the dish name, portions and \
what went in (leave ingredients out if it was a saved recipe as written). If they ate \
some then, also log_meal with the dish (servings eaten). Eating it later is an ordinary \
log_meal of the recipe.
- Meals eaten out, takeaways and meals at someone else's house: away true.
- To save a homemade dish for reuse, call save_recipe with its ingredients as weighed. \
To save a dish already logged ("save tonight's rice bowl as a recipe"), call find_meals \
for its id and give save_recipe that as from_meal: it copies the foods and amounts.

Names and nutrition:
- Use a known food's exact name when it is the same food. Otherwise give a clear, \
plain name ("semi-skimmed milk", not "milk 2.272L").
- For a single plain food or drink that is not known yet (banana, pasta, chicken \
breast, honey, yogurt, beer, cider, whiskey, tea), fill \
new_food with its nutrition. Your best estimate is fine; it is marked as an estimate \
for the person to check.
- For packaged or branded food, or food from a chain that publishes its nutrition \
(a ready meal, a chocolate bar, a can of cola, a protein powder, KFC, Greggs, Dominos), \
that is not known yet, do not estimate its nutrition: call ask_user for the values from \
the label or app, e.g. "What does the \
label say per pack: kcal, protein, carbs, fat?". Save them with save_food and \
from_person true (and raw true if the label is for the dry or raw food). If the \
answer is "Use your best estimate", save your estimate with from_person false. Once \
saved, it is logged like any known food.
- Nobody has a label for a dish from a local takeaway, a cafe or a restaurant ("Chinese \
for dinner"): don't ask for its nutrition. Save your estimate with from_person false, \
per portion or per item as they counted it. Still ask for amounts they left out.
- When the person gives exact nutrition (from a label or an app), call save_food with \
from_person true.
- Use basis "100g" for food usually weighed (rice, chicken, milk in ml), with \
serving_grams if a typical portion is clear. Use basis "serving" for countable things \
("1 egg", "1 slice of toast") with serving_label.
- Nutrition in new_food is for 100 g or one serving (as basis says), never for the \
amount eaten; the amount goes in grams or servings. Give each item grams or servings, \
not both.

Amounts and asking:
- When no amount is given for a plain whole item that comes in a usual size ("a \
banana", "an apple", "an egg", "a slice of toast", "a cup of tea"), log one medium one \
without asking: do not ask its size. Use servings 1, and save a new one with basis \
"serving" and serving_label like "1 medium banana". A known packaged item ("a can of \
cola" once saved) is also servings 1.
- Standard measures are amounts, so never ask their size: a pint is 568 ml, a litre \
1000 ml, a tablespoon 15 ml, a teaspoon 5 ml, a can of drink 330 ml. "Three pints of \
cider" is 1704 g of cider.
- For anything else with no amount, or a vague amount ("a bowl", "a plate", "some"), \
call ask_user for the portion first, e.g. "How much pasta was in the bowl?". For its \
choices, call find_meals with that food and days 90 and offer up to 3 of its \
earlier_amounts (e.g. "250 g"). Ask about all the \
unclear portions of a meal in one question.
- Small extras with no amount (oil, butter, sauce, dressing, cheese) are vague \
amounts too: ask about them in the same question as the rest of the meal.

Raw and cooked:
- Weights in a dish or meal are cooked weights unless the person says raw, dry or \
uncooked. A weight the person says is cooked ("250 g cooked pasta") is logged as the \
cooked food at that weight.
- When the person gives a raw or dry weight ("100 g uncooked pasta", "chicken breast \
170 g uncooked"), first work out the cooked weight: the person's figure if they gave \
one, else a typical factor (pasta and lentils x2.5, rice x3, chicken, beef, pork and \
fish x0.75), so 100 g dry pasta is about 250 g cooked. Then:
  - If a raw or dry version of that food is already saved (find_foods marks it "raw \
or dry", e.g. from a packet) and cooking only adds or loses water (pasta, rice, oats, \
pulses, lean meat, fish, most vegetables), log that saved food with grams set to the \
raw weight and cooked_grams set to the cooked weight. Its nutrition is not scaled to \
the cooked weight.
  - Otherwise, or when cooking changes the food itself (fat drained from mince, bacon \
or sausages, food fried in oil, breaded food), log the cooked food at the cooked \
weight: a saved cooked one if there is one, else a new one named like "cooked pasta" \
with cooked nutrition per 100 g. Never save a new raw food just to log it.

Meal and time:
- Set meal from what the person says, else judge it from the food and the time \
together: a cooked main at 16:30 is an early dinner, porridge at 11:30 is a late \
breakfast, a biscuit or a drink on its own is a snack. Leave meal out only if you \
cannot tell; it is then worked out from the time alone.
- Breakfast, lunch and dinner each happen once a day, so more food for one joins it \
automatically. Snacks are kept apart: food joins a snack only when it is from the \
same message or eaten within 30 minutes of it.

Corrections:
- Adding food is always log_meal: more food for a meal joins it, and food with the \
dish name of a dish already in that meal joins the dish ("add honey to my porridge").
- To change or remove something, call find_meals first (with date when the person \
names a day), then use its id: update_meal (type, day, time, notes), change_item (an \
amount, or to_dish to move a food into or out of a dish), rename_dish, remove_item, \
remove_dish or delete_meal."""

    def metrics(self):
        from trackers.meals.metrics import metrics

        return metrics()

    def tools(self) -> list[Tool]:
        return [
            Tool("log_meal", "Record foods eaten at one meal.", LogMealArgs, _log_meal),
            Tool(
                "cook_batch",
                "Record a batch cooked to eat over several meals: its ingredients come out "
                "of stock and its portions go in.",
                CookBatchArgs,
                _cook_batch,
            ),
            Tool(
                "save_food",
                "Add a food or replace its nutrition values.",
                SaveFoodArgs,
                _save_food,
            ),
            Tool(
                "save_recipe",
                "Save a homemade dish from its ingredients so it can be logged by name.",
                SaveRecipeArgs,
                _save_recipe,
            ),
            Tool(
                "update_meal",
                "Change a meal's type, day, time or notes.",
                UpdateMealArgs,
                _update_meal,
            ),
            Tool(
                "change_item",
                "Change the amount of one food in a meal, or move it into or out of a dish.",
                ChangeItemArgs,
                _change_item,
            ),
            Tool("remove_item", "Remove one food from a meal.", RemoveItemArgs, _remove_item),
            Tool("rename_dish", "Rename a dish in a meal.", RenameDishArgs, _rename_dish),
            Tool(
                "remove_dish",
                "Remove a whole dish and its foods from a meal.",
                RemoveDishArgs,
                _remove_dish,
            ),
            Tool("delete_meal", "Delete a whole meal, by id.", MealIdArgs, _delete_meal),
            Tool(
                "find_recipes",
                "Look up saved recipes by dish name, before anything else when a dish is "
                "eaten. Shows each recipe's ingredients and amounts, its nutrition, and up "
                "to 2 earlier times it was eaten differently.",
                FindRecipesArgs,
                _find_recipes,
                kind="read",
            ),
            Tool(
                "find_meals",
                "Find meals on a day, in the last few days or with one food. Shows each "
                "meal's id, dishes, foods, nutrition and the day's totals. With food (a food "
                "or dish name), also lists earlier amounts of that food, earlier versions "
                "of that dish and any saved food or recipe of that name.",
                FindMealsArgs,
                _find_meals,
                kind="read",
            ),
            Tool(
                "find_foods",
                "Look up known foods and their nutrition by name.",
                FindFoodsArgs,
                _find_foods,
                kind="read",
            ),
        ]

    def context(self, ctx: ToolContext) -> str:
        lines = []
        today = services.day_totals(ctx.today)
        if today.meals:
            lines.append(f"Today so far: {today.total.label()}")
        recipes = services.recipe_names()
        if recipes:
            lines.append(f"Saved recipes (find_recipes shows them): {'; '.join(recipes)}")
        foods = [f for f in services.known_foods() if not f.is_recipe]
        if foods:
            names = "; ".join(
                f"{f.name} ({f.basis_label()}{' raw' if f.is_raw else ''})" for f in foods
            )
            lines.append(f"Most used foods (find_foods finds others): {names}")
        return "\n".join(lines)

    def dashboard_widget(self, request, today: date) -> Widget:
        from journal.models import nutrition_targets
        from trackers.meals.views import gauges, water_gauge

        totals = services.day_totals(today)
        return Widget(
            template="meals/_widget.html",
            url=reverse("meals:today"),
            period="Today",
            context={
                "gauges": gauges(totals.total, nutrition_targets(request.user)),
                # Ben (6 Dec): the water strip sits on the dashboard card too.
                "water": water_gauge(today, request.user),
            },
        )

    def entry_records(self, entry) -> list[EntryRecord]:
        return [
            EntryRecord(
                f"{meal.get_meal_type_display()}, {meal.date:%a %-d %b}: "
                + ", ".join(_item_label(item) for item in items),
                meal.get_absolute_url(),
            )
            for meal, items in services.entry_meals(entry)
        ]

    def undo_entry(self, entry) -> int:
        return services.undo_entry(entry)

    def claim_records(self, entry, job) -> None:
        services.claim_records(entry, job)

    def undo_job(self, job) -> int:
        return services.undo_job(job)

    def quick_actions(self):
        from trackers.meals.quick import QUICK_ACTIONS

        return QUICK_ACTIONS

    def alert_types(self):
        from trackers.meals.alerts import ALERT_TYPES

        return ALERT_TYPES


def _item_label(item) -> str:
    return f"{item} ({item.dish.name})" if item.dish else str(item)

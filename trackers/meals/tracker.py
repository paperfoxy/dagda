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


def _words(text: str) -> list[str]:
    return [w.casefold().removesuffix("s") for w in re.findall(r"[^\W\d_]+", text)]


_JOINS = set("and with for on in at from to then plus as".split())
_ANY_SIZE = set("of x small medium large big".split())
# One of these can hold several of the thing, so three typed may not be three of them.
_HOLDS_MANY = set(
    _words("portion serving pack packet bag box tub tin can plate bowl handful order bucket")
)


def _count_is_its_own(ctx: ToolContext, item: MealItemArgs, count: float) -> bool | None:
    """Whether the number they typed is plainly how many servings of this food there were:
    "3 dough balls" for dough balls saved per ball. False when it was typed for something
    else ("3 chicken drumsticks" for chicken thigh), None when it can't be told."""
    said = spoken.digits(" ".join([_entry_text(ctx), *_answers(ctx)]))
    name = _words(item.food)
    head = (_words(re.split(r"[(,]", item.food)[0]) or name or [""])[-1]  # the thing itself
    known = services.find_food(item.food)
    given = item.new_food
    label = known.serving_label if known else given.serving_label if given else ""
    unit = _words(label)
    elsewhere = False
    for match in re.finditer(rf"(?<![\d.:]){count:g}\s+((?:[^\W\d_]+[ \t]*)+)", said):
        phrase = []
        for word in _words(match[1]):
            if word in _JOINS:
                break
            phrase.append(word)
        if not name or not phrase or not set(phrase) & set(name):
            continue
        if head not in phrase and head in _words(said):
            elsewhere = True  # theirs is named in other words: "a portion of chicken thigh"
            continue
        start = re.match(r"\s*(\d+(?:\.\d+)?)", label)
        fits = (
            phrase[-1] == head
            and set(phrase) <= {*name, *unit, *_ANY_SIZE}
            and unit
            and (start is None or float(start[1]) == 1)
            and not (set(unit) & _HOLDS_MANY) - set(phrase)
        )
        return True if fits else None
    return False if elsewhere else None


def _fill_in_counts(
    ctx: ToolContext, args: LogMealArgs, typed: dict
) -> tuple[list[str], ToolResult | None]:
    """With no amount an item counts as one, so "2 sausages" was saved as 1 (entry 6). A
    count that is plainly the item's own goes in for it; sending it back cost up to eight
    rounds, and ended with 3 dough balls as 540 g (entries 120 and 134). Returns what was
    filled in, or what to send back."""
    filled = []
    for item in args.items:
        unit, count = typed.get(item.food, ("", 0))
        if item.grams is not None or item.servings is not None or not count:
            continue
        if (unit, count) == ONE:
            continue
        came = f"{item.food} came with no amount, which counts as one, but they typed {count:g}"
        example = json.dumps({"food": item.food, unit: count}, ensure_ascii=False)
        if unit == "grams":
            return filled, ToolResult(
                False,
                f"{came} g. Say how much in that item, like {example}, and send the rest as "
                "it was.",
            )
        own = _count_is_its_own(ctx, item, count)
        if own is False:
            continue
        known = services.find_food(item.food)
        food = known or item.new_food
        if food and food.basis == Food.Basis.PER_100G and not food.serving_grams:
            how = (
                f"It is saved per 100 g, so send the weight of all {count:g} together as grams."
                if known
                else 'Its new_food is per 100 g: give it for one of them instead, with "basis": '
                f'"serving", and "servings": {count:g} beside "food".'
            )
            return filled, ToolResult(False, f"{came}. {how} Send the rest as it was.")
        if not own:
            return filled, ToolResult(
                False,
                f"{came}. Say how much in that item, like {example}, and send the rest as it was.",
            )
        item.servings = count
        filled.append(f"{count:g} of {item.food}")
    return filled, None


# A meal or a course is not a dish: "(lunch)" and "(dessert)" would become recipes.
_NOT_A_DISH = set(
    "breakfast brunch lunch dinner tea supper snack snacks starter main side sides dessert "
    "pudding meal food drinks".split()
)
_DATED = re.compile(
    r"\b20\d\d\b|\b\d{1,2}(?:st|nd|rd|th)? (?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)",
    re.IGNORECASE,
)


def _tidy_items(ctx: ToolContext, args: LogMealArgs) -> None:
    """Put right slips that cost brigit a round each time: leaving out the nutrition it
    gave in a call that was refused, naming the whole meal ("Fish dinner 3 May 2026",
    "Pub lunch [pie, chips]") as if it were a dish, which would become a recipe, and
    giving an ordinary food's weight as cooked_grams."""
    refused = ctx.job.tool_calls.filter(tool="log_meal", ok=False) if ctx.job else []
    sent = {}
    for call in refused:  # oldest first, so the latest wins
        items = call.arguments.get("items") if isinstance(call.arguments, dict) else None
        for old in items if isinstance(items, list) else []:
            if isinstance(old, dict) and old.get("new_food"):
                sent[str(old.get("food")).casefold()] = old["new_food"]
    for item in args.items:
        if item.dish and (
            _DATED.search(item.dish)
            or "[" in item.dish
            or item.dish.strip().casefold() in _NOT_A_DISH
        ):
            item.dish = None
        if item.cooked_grams and item.grams is None:
            # For anything not saved raw, the cooked weight is simply the weight.
            food = services.find_food(item.food)
            if food is None or not food.is_raw:
                item.grams = item.cooked_grams if item.servings is None else None
                item.cooked_grams = None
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
    filled, back = _fill_in_counts(ctx, args, typed)
    if back:
        return back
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
    counted = f". Counted as they typed it: {', '.join(filled)}" if filled else ""
    usual = _usual_amounts(ctx, args, typed)
    return ToolResult(
        True, f"{verb} {services.describe_meal(meal)}{counted}{usual}", {"meal_id": meal.pk}
    )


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
    version = "0.38.5"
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
    guidance = """What they ate and drank, except plain water. Tea counts here and in Water.
- A dish is shown as its name with its foods in brackets: "Rice bowl [200 g rice, 150 g chicken \
breast]". Other foods in a meal were eaten on their own.
- Nutrition is shown as "520 kcal, P 30 g, C 60 g, F 15 g" (protein, carbs, fat). A leading ~ \
means part of it is an estimate."""
    change_guidance = """What has to hold:
- The amounts are theirs. Ask for the ones they left out; "Amounts" below says what counts as \
given.
- Packaged and branded food, and food from a chain that publishes its nutrition (a ready meal, a \
chocolate bar, a protein powder, KFC, Greggs), has a label or an app that they can read and you \
can't. If it isn't a known food yet, ask them: "What does the label say per pack: kcal, protein, \
carbs, fat?". Estimate it only if they choose "Use your best estimate".
- A mixed dish goes in as its ingredients, never as one new food with guessed nutrition. (One \
from a takeaway, cafe or restaurant is different: see "Nutrition".)

Dishes and recipes:
- Anything that could be a dish ("rice bowl", "stir fry", "salad", "sandwich", "curry", "my \
overnight oats") may have a saved recipe. "Saved recipes" lists their names, and find_recipes \
shows what is in one.
- There is a recipe and they didn't say it was the usual or give amounts: they often change it, \
so ask. "Was the rice bowl your usual (200 g rice, 150 g chicken), or different?" Good choices \
are the recipe as written, then up to 2 of its earlier_versions.
- The usual, the recipe picked, or "Use your best estimate": log the recipe by its name, servings \
1 or the portion they said. It becomes a dish with the ingredients copied in, so a change for \
this time ("extra berries") is made to that dish and not to the recipe.
- An earlier version, or their own list of what was in it: each ingredient is its own item, with \
dish set to the recipe's name.
- No recipe: ask what was in it and roughly how much of each. find_meals with the dish name and \
days 90 gives earlier_dishes, and up to 3 make good choices, written like "200 g rice, 150 g \
chicken, 80 g broccoli". Each ingredient is its own item, with dish set to the dish's name. "Use \
your best estimate" means a typical version, still as separate ingredients.
- A batch to eat over several meals ("made a pot of chilli, 4 portions") is cook_batch, with what \
went in, or no ingredients if it was a saved recipe as written. If they ate some then, that part \
is a log_meal too. Eating it later is an ordinary log_meal of the recipe.
- save_recipe keeps a homemade dish from its ingredients as weighed. For one already logged \
("save tonight's rice bowl as a recipe"), from_meal with the id from find_meals copies its foods \
and amounts.

Nutrition:
- A known food keeps its exact name, but only when it is the same food: "chicken mini fillets" \
are not "chicken breast", and toast is not a roll. find_foods finds the ones not listed. A new \
one gets a clear, plain name ("semi-skimmed milk", not "milk 2.272L").
- A plain food or drink that isn't known yet (banana, pasta, chicken breast, honey, beer, cider, \
tea) goes in with new_food and your best estimate. It is marked as an estimate for them to check.
- Nobody has a label for a dish from a local takeaway, a cafe or a restaurant ("Chinese for \
dinner"), so estimate its nutrition, per portion or per item as they counted it, and save it as \
one food. The amounts are still theirs.
- Values they gave from a label or an app are save_food with from_person true, and raw true if \
the label is for the dry or raw food. Once saved, it is logged like any known food.
- basis is "100g" for food that is usually weighed (rice, chicken, milk in ml) and "serving" for \
countable things ("1 egg", "1 slice of toast"), with a serving_label. The values are for that 100 \
g or one serving, never for the amount eaten.
- How much they ate goes in grams or in servings, not both.

Amounts:
- One plain whole thing of a usual size ("a banana", "an egg", "a slice of toast", "a cup of \
tea") is an amount: servings 1, a medium one, with no need to ask. A new one gets basis "serving" \
and a serving_label like "1 medium banana". A known packaged thing ("a can of cola") is servings \
1 too.
- Standard measures are amounts: a pint is 568 ml, a litre 1000 ml, a tablespoon 15 ml, a \
teaspoon 5 ml, a can of drink 330 ml. "Three pints of cider" is 1704 g of cider.
- "The same again", or an earlier message like this one that was saved, gives the amount too.
- Anything else with no amount, or a vague one ("a bowl", "a plate", "some"), is for them to say: \
"How much pasta was in the bowl?". So are small extras in a dish (oil, butter, sauce, dressing, \
cheese). One question can cover the whole meal.
- find_meals with that food and days 90 gives earlier_amounts, and up to 3 make good choices \
("250 g").

Raw and cooked:
- A weight is the cooked weight unless they say raw, dry or uncooked.
- For a raw or dry weight ("100 g uncooked pasta"), start with the cooked weight: theirs if they \
gave one, else a typical factor (pasta and lentils x2.5, rice x3, chicken, beef, pork and fish \
x0.75), so 100 g dry pasta is about 250 g cooked.
- If a raw or dry version of the food is already saved (find_foods marks it "raw or dry") and \
cooking only adds or loses water (pasta, rice, oats, pulses, lean meat, fish, most vegetables), \
log that one: grams is the raw weight and cooked_grams the cooked weight. That is the only use of \
cooked_grams.
- Otherwise, or when cooking changes the food itself (fat drained from mince, bacon or sausages, \
frying in oil, breaded food), log the cooked food at the cooked weight: a saved one, or a new one \
named like "cooked pasta" with cooked nutrition. A new raw food isn't saved just to log it.

Meal and time:
- The meal is what they say it was, or else what the food and the time suggest together: a cooked \
main at 16:30 is an early dinner, porridge at 11:30 a late breakfast, a biscuit or a drink on its \
own a snack.
- Breakfast, lunch and dinner happen once a day, so more food for one joins it by itself. Food \
joins a snack only from the same message or within 30 minutes of it.
- away is true for meals out, takeaways and meals at someone else's house.

Changing what is there:
- Adding food is always log_meal: it joins that day's meal, and with a dish's name it joins the \
dish ("add honey to my porridge").
- update_meal changes the type, day, time or notes; change_item an amount, or which dish a food \
is in; rename_dish, remove_item, remove_dish and delete_meal do what they say. All use the id \
from find_meals."""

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

from __future__ import annotations

import re
from datetime import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent.contract import Tool, ToolContext, ToolResult, Tracker
from agent.dates import resolve_date
from agent.prompts import DATE_WORDS, TIME_WORDS
from trackers.meals import services
from trackers.meals.models import Food, Meal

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

    def to_values(self) -> services.FoodValues:
        return services.FoodValues(**self.model_dump())


class ItemArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    food: str = Field(min_length=1, description="Food name; use a known food's exact name")
    grams: float | None = Field(default=None, gt=0, description="Amount in grams (or ml)")
    servings: float | None = Field(default=None, gt=0, description="Amount in servings")
    new_food: NutritionArgs | None = Field(
        default=None,
        description="Only for a food that is not known yet: its nutrition (an estimate is fine)",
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
    items: list[ItemArgs] = Field(min_length=1)
    notes: str = Field(default="", description="Anything else the person said about it")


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
    ingredients: list[ItemArgs] = Field(
        min_length=1, description="Every ingredient with its amount"
    )
    servings: float | None = Field(
        default=None, gt=0, description="How many servings the whole recipe makes"
    )
    cooked_grams: float | None = Field(
        default=None, gt=0, description="Weight of the finished dish, if known"
    )


class FindMealsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str | None = Field(default=None, description=f"Only this day: {DATE_WORDS}")
    days: int = Field(
        default=3, ge=1, le=31, description="Look back this many days (ignored with date)"
    )
    food: str | None = Field(default=None, description="Only meals containing this food")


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
    time: str | None = Field(default=None, description=f"New time: {TIME_WORDS}")
    notes: str | None = Field(default=None, description="New notes, replacing the old ones")


class ChangeItemArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meal_id: int = Field(description="The id from find_meals")
    food: str = Field(min_length=1, description="Food name as find_meals shows it")
    grams: float | None = Field(default=None, gt=0, description="New amount in grams")
    servings: float | None = Field(default=None, gt=0, description="New amount in servings")


class RemoveItemArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    meal_id: int = Field(description="The id from find_meals")
    food: str = Field(min_length=1, description="Food name as find_meals shows it")


def _get_meal(meal_id: int) -> Meal:
    meal = Meal.objects.filter(pk=meal_id).first()
    if meal is None:
        raise ValueError(f"No meal has id {meal_id}. Use find_meals to get the id.")
    return meal


def _food_line(food: Food) -> str:
    serving = ""
    if food.basis == Food.Basis.PER_100G and food.serving_grams:
        serving = f"; 1 serving = {food.serving_grams:g} g"
    flag = " (estimate)" if food.is_estimate else ""
    return f"{food.name}: {food.values.label().lstrip('~')} {food.basis_label()}{serving}{flag}"


def _log_meal(ctx: ToolContext, args: LogMealArgs) -> ToolResult:
    # "today" means the day the entry was typed, even if the job runs after midnight.
    entered = ctx.entered_at
    day = resolve_date(args.date, entered.date())
    at = _parse_time(args.time)
    if at is None:
        # Unless told otherwise, the food was eaten when the entry was typed,
        # as long as that fits the day and the meal named.
        if day == entered.date() and (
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
    )
    verb = "Logged" if created else "Added to"
    return ToolResult(True, f"{verb} {services.describe_meal(meal)}", {"meal_id": meal.pk})


def _save_food(ctx: ToolContext, args: SaveFoodArgs) -> ToolResult:
    food, created = services.save_food(
        args.name, args.nutrition.to_values(), estimate=not args.from_person
    )
    services.refresh_recipes_using(food)
    verb = "Added" if created else "Updated"
    return ToolResult(True, f"{verb} {_food_line(food)}")


def _save_recipe(ctx: ToolContext, args: SaveRecipeArgs) -> ToolResult:
    recipe, created = services.save_recipe(
        args.name,
        [item.to_item() for item in args.ingredients],
        servings=args.servings,
        cooked_grams=args.cooked_grams,
    )
    services.refresh_recipes_using(recipe)
    verb = "Saved recipe" if created else "Updated recipe"
    return ToolResult(True, f"{verb} {_food_line(recipe)}")


def _find_meals(ctx: ToolContext, args: FindMealsArgs) -> ToolResult:
    on = resolve_date(args.date, ctx.today) if args.date else None
    meals = services.find_meals(ctx.today, on=on, days=args.days, food=args.food)
    if not meals:
        when = f"on {on:%a %d %b %Y}" if on else f"in the last {args.days} days"
        return ToolResult(True, f"No meals {when}.")
    days = sorted({m.date for m in meals})
    totals = [f"{d:%a %d %b}: {services.day_totals(d).total.label()}" for d in days]
    return ToolResult(
        True,
        f"{len(meals)} meal(s).",
        {"meals": [services.describe_meal(m) for m in meals], "day_totals": totals},
    )


def _find_foods(ctx: ToolContext, args: FindFoodsArgs) -> ToolResult:
    foods = list(Food.objects.filter(key__contains=" ".join(args.name.lower().split()))[:15])
    if not foods:
        return ToolResult(True, f"No foods match {args.name!r}.")
    return ToolResult(True, f"{len(foods)} food(s).", {"foods": [_food_line(f) for f in foods]})


def _delete_meal(ctx: ToolContext, args: MealIdArgs) -> ToolResult:
    meal = _get_meal(args.meal_id)
    description = services.describe_meal(meal)
    meal.delete()
    return ToolResult(True, f"Deleted {description}", {"meal_id": args.meal_id})


def _update_meal(ctx: ToolContext, args: UpdateMealArgs) -> ToolResult:
    meal = _get_meal(args.meal_id)
    if args.meal:
        meal.meal_type = args.meal
    if args.date:
        meal.date = resolve_date(args.date, ctx.today)
    if args.time:
        meal.time = _parse_time(args.time)
    if args.notes is not None:
        meal.notes = args.notes
    meal.save()
    return ToolResult(True, f"Updated {services.describe_meal(meal)}", {"meal_id": meal.pk})


def _change_item(ctx: ToolContext, args: ChangeItemArgs) -> ToolResult:
    meal = _get_meal(args.meal_id)
    services.set_item_amount(meal, args.food, grams=args.grams, servings=args.servings)
    return ToolResult(True, f"Changed {services.describe_meal(meal)}", {"meal_id": meal.pk})


def _remove_item(ctx: ToolContext, args: RemoveItemArgs) -> ToolResult:
    meal = _get_meal(args.meal_id)
    if services.remove_item(meal, args.food):
        return ToolResult(True, f"Removed {args.food}; the meal was empty, so it was deleted.")
    return ToolResult(True, f"Removed {args.food}. Now: {services.describe_meal(meal)}")


class MealsTracker(Tracker):
    slug = "meals"
    name = "Meals"
    version = "0.4.0"
    description = "Food and drink: meals, snacks, foods' nutrition and recipes."
    analyse_hint = (
        "one task per meal (breakfast, lunch, dinner or snack) with all its foods; "
        "a food's nutrition or a recipe is its own task."
    )
    guidance = """Meals rules:
- Meals are found by id: find_meals shows each one as [id N]. Foods are found by name.
- Nutrition is shown as "520 kcal, P 30 g, C 60 g, F 15 g" (protein, carbs, fat). \
A leading ~ means part of it is an estimate."""
    change_guidance = """- Use a known food's exact name when it is the same food. Otherwise give \
a clear, plain name ("semi-skimmed milk", not "milk 2.272L").
- For a plain food that is not known yet (banana, pasta, chicken breast), fill new_food \
with its nutrition. Your best estimate is fine; it is marked as an estimate for the \
person to check.
- For pre-made or packaged food that is not known yet (a ready meal, a takeaway, a \
restaurant dish, a branded product), do not estimate its nutrition: call ask_user for \
the values from the label or app, e.g. "What does the label say per pack: kcal, \
protein, carbs, fat?". Save them with save_food and from_person true.
- Use basis "100g" for food usually weighed (rice, chicken, milk in ml), with \
serving_grams if a typical portion is clear. Use basis "serving" for countable things \
("1 egg", "1 slice of toast") with serving_label.
- Nutrition in new_food is for 100 g or one serving (as basis says), never for the \
amount eaten; the amount goes in grams or servings.
- Give each item grams or servings, not both.
- When no amount is given for a whole item that comes in a usual size ("a banana", \
"an apple", "an egg", "a slice of toast", "a biscuit", "a cup of tea", "a can of \
cola"), log servings 1 of a medium one without asking: do not ask its size. Save a new \
one with basis "serving" and serving_label like "1 medium banana". For \
anything else, or a vague amount ("a bowl", "a plate", "some"), call ask_user for the \
portion first, e.g. "How much pasta was in the bowl?" with choices like "Small, about \
150 g", "Medium, about 250 g", "Large, about 350 g", "Use your best estimate". Ask \
about all the unclear portions of a meal in one question.
- When the person gives a raw or dry weight ("100 g uncooked pasta", "chicken breast \
170 g uncooked"), log the cooked food at its cooked weight, not the raw food: use a \
name like "cooked pasta" and convert the weight with a typical factor (pasta and \
lentils x2.5, rice x3, oats as porridge x4, chicken, beef, pork and fish x0.75). \
100 g dry pasta is 250 g cooked pasta; 170 g raw chicken breast is 128 g cooked \
chicken breast. The nutrition stays the cooked food's per 100 g.
- A saved recipe is logged like any food, by its name: servings for a portion of it, \
or grams if you know the weight.
- Leave out time unless the person says when they ate; the food is then taken as \
eaten when they typed the message.
- Set meal from what the person says, else judge it from the food and the time \
together: a cooked main at 16:30 is an early dinner, porridge at 11:30 is a late \
breakfast, a biscuit or a drink on its own is a snack. Leave meal out only if you \
cannot tell; it is then worked out from the time alone.
- Breakfast, lunch and dinner each happen once a day, so more food for one joins it \
automatically. Snacks are kept apart: food joins a snack only when it is from the \
same message or eaten within 30 minutes of it.
- When the person gives exact nutrition (from a label or an app), call save_food with \
from_person true. To save a homemade dish for reuse, call save_recipe.
- To correct or delete a meal, call find_meals first (with date when the person names a \
day), then use update_meal, change_item, remove_item or delete_meal with its id. Never \
call log_meal to correct or delete something."""

    def tools(self) -> list[Tool]:
        return [
            Tool("log_meal", "Record foods eaten at one meal.", LogMealArgs, _log_meal),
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
                "Change the amount of one food in a meal.",
                ChangeItemArgs,
                _change_item,
            ),
            Tool("remove_item", "Remove one food from a meal.", RemoveItemArgs, _remove_item),
            Tool("delete_meal", "Delete a whole meal, by id.", MealIdArgs, _delete_meal),
            Tool(
                "find_meals",
                "Find meals on a day, in the last few days or with one food. Shows each "
                "meal's id, foods, nutrition and the day's totals.",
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
        foods = services.known_foods()
        if foods:
            names = "; ".join(f"{f.name} ({f.basis_label()})" for f in foods)
            lines.append(f"Most used foods (find_foods finds others): {names}")
        return "\n".join(lines)

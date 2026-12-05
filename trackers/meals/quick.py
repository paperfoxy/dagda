"""Meals' quick actions for the device API: log a saved food or recipe with no LLM."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent.contract import QuickAction, ToolContext, ToolResult
from trackers.meals import services
from trackers.meals.tracker import MealType


class QuickLogArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    food: str = Field(min_length=1, max_length=120, description="A saved food or recipe")
    grams: float | None = Field(default=None, gt=0, le=5000)
    servings: float | None = Field(default=None, gt=0, le=50)
    meal: MealType | None = Field(
        default=None, description="breakfast, lunch, dinner or snack; worked out from the time"
    )

    @model_validator(mode="after")
    def _one_amount(self):
        if self.grams is not None and self.servings is not None:
            raise ValueError("give grams or servings, not both")
        return self


def _quick_log(ctx: ToolContext, args: QuickLogArgs) -> ToolResult:
    food = services.find_food(args.food)
    if food is None:
        # A button can't answer questions, so it only logs what Dagda already knows.
        return ToolResult(False, f"No saved food or recipe called {args.food!r}.")
    servings = args.servings if args.grams is None and args.servings is not None else None
    if args.grams is None and servings is None:
        servings = 1
    at = ctx.entered_at.time().replace(second=0, microsecond=0)
    meal, created = services.log_meal(
        day=ctx.entered_at.date(),
        meal_type=args.meal,
        items=[services.ItemData(food=food.name, grams=args.grams, servings=servings)],
        at=at,
        source_entry=ctx.entry,
        user=ctx.entry.user if ctx.entry else None,
    )
    if args.grams is not None:
        amount = f"{args.grams:g} g"
    else:
        amount = f"{servings:g} serving{'' if servings == 1 else 's'}"
    where = meal.get_meal_type_display().lower()
    verb = f"Logged {where}" if created else f"Added to {where}"
    # Short, for the device's reply and the History row (no ids: nobody reads them here).
    return ToolResult(True, f"{verb}: {amount} {food.name}", {"meal_id": meal.pk})


QUICK_ACTIONS = [
    QuickAction(
        "log",
        "Log a saved food or recipe: one serving unless grams or servings are given.",
        QuickLogArgs,
        _quick_log,
        example={"food": "Porridge", "servings": 1},
    ),
]

from __future__ import annotations

import re
from datetime import time

from django.urls import reverse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent.amounts import typed_volume, was_typed
from agent.contract import (
    EntryRecord,
    HealthType,
    QuickAction,
    Tool,
    ToolContext,
    ToolResult,
    Tracker,
)
from agent.dates import resolve_date
from agent.prompts import DATE_WORDS, LEAVE_BLANK, TIME_WORDS
from dagda import days
from journal.revisions import keep
from trackers.water import services
from trackers.water.models import Drink

KIND = "water or tea (tea counts towards water; coffee and squash do not count)"


def _check_time(value: str | None) -> str | None:
    if value is not None and not re.fullmatch(r"\d{1,2}:\d{2}", value):
        raise ValueError("time must look like 14:30")
    return value


class LogDrinkArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Drink.Kind = Field(default=Drink.Kind.WATER, description=KIND)
    container: str | None = Field(
        default=None, description="A saved container (glass, bottle, mug, big mug...)"
    )
    count: int = Field(default=1, ge=1, le=20, description="How many, e.g. 2 glasses")
    amount: float | None = Field(
        default=None, gt=0, le=10000, description="Only when the person gave an amount"
    )
    unit: str | None = Field(default=None, description="With amount: ml, l or pint")
    date: str = Field(default="today", description=DATE_WORDS)
    time: str | None = Field(
        default=None, description=f"{TIME_WORDS}. Leave out unless the person says when"
    )

    @field_validator("time")
    @classmethod
    def _time(cls, value: str | None) -> str | None:
        return _check_time(value)


class FindDrinksArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int = Field(default=2, ge=1, le=60, description="Look back this many days")


class DrinkIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    drink_id: int = Field(description="The id from find_drinks")


def _parse_time(value: str | None) -> time | None:
    if not value:
        return None
    hours, minutes = (int(p) for p in value.split(":"))
    if hours > 23 or minutes > 59:
        raise ValueError("time is not a real time of day.")
    return time(hours, minutes)


def _when(ctx: ToolContext, date_word: str, at_text: str | None):
    day = resolve_date(date_word, ctx.today)
    at = _parse_time(at_text)
    if at is not None:
        return days.at_on(day, at)
    if day == ctx.today:
        return ctx.entered_at  # no time: drunk when it was typed
    return days.at_on(day, time(12, 0))


_TEA_IS_A_MUG = (
    'No container was sent. Tea with no size said is their usual: container "mug", no amount.'
)


def _use_container(ctx: ToolContext, args: LogDrinkArgs) -> None:
    """Take a container as one where brigit also worked out its size ("320 ml, mug") or gave
    it as the unit ("1 cup"): refusing those lost a cafe tea in both replays of 28 Dec."""
    if args.amount is None:
        return
    unit = (args.unit or "").lower().rstrip("s")
    if unit not in services.UNITS and services.find_container(args.unit or ""):
        if args.amount == int(args.amount) and 1 <= args.amount <= 20:
            args.container, args.count = args.unit, int(args.amount)
            args.amount = args.unit = None
    elif args.container and unit in services.UNITS and services.find_container(args.container):
        given = was_typed(ctx, args.amount) or typed_volume(ctx, args.amount * services.UNITS[unit])
        if not given:
            args.amount = args.unit = None


def _amount_ml(ctx: ToolContext, args: LogDrinkArgs) -> tuple[int | None, str]:
    """The ml for this call, or None and the reason brigit must go back and ask."""
    _use_container(ctx, args)
    if args.amount is not None:
        unit = (args.unit or "").lower().rstrip("s")
        if unit not in services.UNITS:
            return None, "unit must be ml, l or pint."
        each = args.amount * services.UNITS[unit]
        typed = was_typed(ctx, args.amount) or typed_volume(ctx, each)
        if not typed:
            if args.kind == Drink.Kind.TEA and services.find_container("mug"):
                return None, _TEA_IS_A_MUG
            return None, (
                "The person gave no amount, so that one would be a guess. Use their "
                "container if they named one, else call ask_user for how much."
            )
        return round(each * args.count), ""
    if args.container:
        container = services.find_container(args.container)
        if container is None:
            known = services.containers_line() or "none saved"
            return None, (
                f"No saved container called {args.container!r} (saved: {known}). Call "
                "ask_user for how much they drank, in ml."
            )
        if not container.ml:
            return None, (
                f"The {container.name} has no measured size yet. Call ask_user for how much "
                "they drank, in ml."
            )
        return container.ml * args.count, ""
    if args.kind == Drink.Kind.TEA and services.find_container("mug"):
        return None, _TEA_IS_A_MUG
    return None, "No container or amount was sent. If they named neither, call ask_user."


def _log(ctx: ToolContext, args: LogDrinkArgs, source: str = Drink.Source.TYPED) -> ToolResult:
    ml, why = _amount_ml(ctx, args)
    if ml is None:
        return ToolResult(False, why)
    container = services.find_container(args.container) if args.container else None
    drink = Drink.objects.create(
        user=ctx.entry.user if ctx.entry else None,
        drunk_at=_when(ctx, args.date, args.time).replace(second=0, microsecond=0),
        ml=ml,
        kind=args.kind,
        container=container if args.amount is None else None,
        count=args.count,
        source=source,
        source_entry=ctx.entry,
    )
    total = services.day_total(drink.day)
    return ToolResult(
        True,
        f"Logged {services.describe(drink)}. {total} ml that day.",
        {"drink_id": drink.pk},
    )


def _log_drink(ctx: ToolContext, args: LogDrinkArgs) -> ToolResult:
    return _log(ctx, args)


def _find_drinks(ctx: ToolContext, args: FindDrinksArgs) -> ToolResult:
    found = services.recent(ctx.today, args.days)
    if not found:
        return ToolResult(True, f"No drinks in the last {args.days} days.")
    return ToolResult(
        True,
        f"{len(found)} drink{'' if len(found) == 1 else 's'}, newest first.",
        {"drinks": [f"[id {d.pk}] {services.describe(d)}" for d in found]},
    )


def _delete_drink(ctx: ToolContext, args: DrinkIdArgs) -> ToolResult:
    drink = Drink.objects.filter(pk=args.drink_id).first()
    if drink is None:
        raise ValueError(f"No drink has id {args.drink_id}. Use find_drinks to get the id.")
    description = services.describe(drink)
    keep(ctx, drink, label=f"Deleted: {description}")
    drink.delete()
    return ToolResult(True, f"Deleted {description}", {"drink_id": args.drink_id})


class QuickDrinkArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    container: str = Field(default="glass", min_length=1, max_length=40)
    kind: Drink.Kind = Field(default=Drink.Kind.WATER)


def _quick_drink(ctx: ToolContext, args: QuickDrinkArgs) -> ToolResult:
    # A button can't answer questions: only measured containers work.
    log_args = LogDrinkArgs(kind=args.kind, container=args.container)
    return _log(ctx, log_args, source=Drink.Source.BUTTON)


class WaterTracker(Tracker):
    slug = "water"
    name = "Water"
    version = "0.6.5"
    note_amounts = True
    icon = "drop"
    dashboard_order = 45
    description = (
        "Drinks of water and tea (tea counts as water), including tea mentioned with a "
        "meal. Not coffee, squash or other drinks."
    )
    analyse_hint = (
        'one task per entry, with every drink in it. Tea drunk with a meal ("toast and a '
        'cup of tea") gets a water task as well as the meals task.'
    )
    # Review 4: an estimate was offered and then refused (amounts must be typed), so
    # brigit looped. Like the other body trackers, the last button leaves it blank.
    fallback_choice = LEAVE_BLANK
    fallback_rule = (
        'If the answer is "Leave it blank", log nothing. Never make up an amount yourself.'
    )
    guidance = """Water and tea they drank. Coffee, squash, juice and other drinks don't count \
here."""
    change_guidance = """What has to hold:
- How much is theirs: an amount they typed, or a container of theirs with a measured size. If \
there is neither, ask how much they drank, in ml.
How it works:
- An amount goes in with its unit, as they said it ("500ml", "1.5 litres", "a pint"): ml, l or \
pint.
- A saved container goes in by name: "2 big mugs" is container big mug, count 2. A cup is the \
mug, and tea with no container named is a mug too.
- There is no tool to change a drink. "That was the bottle, not a glass" is delete_drink with the \
id from find_drinks, then log_drink with the right one."""

    def learn(self, phrase: str, meaning: str) -> str | None:
        """'My water bottle' = 750 ml fills in the bottle's size in Settings, rather than
        a note: then "a bottle" and the water button use it too."""
        container = services.find_container(phrase)
        sizes = re.findall(r"(\d+(?:\.\d+)?)\s*(ml|l|litres?|liters?)\b", meaning.lower())
        if container is None or container.ml or len(sizes) != 1:
            return None
        amount, unit = sizes[0]
        ml = round(float(amount) * (1 if unit == "ml" else 1000))
        if not 0 < ml <= 5000:
            return None
        container.ml = ml
        container.save(update_fields=["ml"])
        return f"Saved the {container.name}'s size: {ml} ml."

    def metrics(self):
        from trackers.water.metrics import metrics

        return metrics()

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="log_drink",
                description="Record a drink of water or tea, by container or amount.",
                args=LogDrinkArgs,
                handler=_log_drink,
            ),
            Tool(
                name="delete_drink",
                description="Delete a drink, by id.",
                args=DrinkIdArgs,
                handler=_delete_drink,
            ),
            Tool(
                name="find_drinks",
                description="List recent drinks with their ids, newest first.",
                args=FindDrinksArgs,
                handler=_find_drinks,
                kind="read",
            ),
        ]

    def overlooked(self, text, entry) -> str:
        # tea with a meal belongs here too, and is easily left out (entries 95 and 119);
        # "had pasta for tea" is a meal
        tea = re.search(r"(?<!\bfor )(?<!\bmy )(?<!\bat )\btea\b(?! ?time)", text, re.IGNORECASE)
        if not tea or Drink.objects.filter(source_entry=entry, kind=Drink.Kind.TEA).exists():
            return ""
        return "They mention tea, and there is none in Water for this message."

    def context(self, ctx: ToolContext) -> str:
        lines = []
        containers = services.containers_line()
        if containers:
            lines.append("Saved containers: " + containers)
        lines.append(f"Today so far: {services.day_total(ctx.today)} ml")
        return "\n".join(lines)

    def entry_records(self, entry) -> list[EntryRecord]:
        url = reverse("meals:today")
        return [
            EntryRecord(services.describe(d), url) for d in Drink.objects.filter(source_entry=entry)
        ]

    def undo_entry(self, entry) -> int:
        return services.undo_entry(entry)

    def claim_records(self, entry, job) -> None:
        services.claim_records(entry, job)

    def undo_job(self, job) -> int:
        return services.undo_job(job)

    def quick_actions(self) -> list[QuickAction]:
        return [
            QuickAction(
                "drink",
                "Log one of a saved container (glass by default) of water, or tea.",
                QuickDrinkArgs,
                _quick_drink,
                example={"container": "bottle"},
            )
        ]

    def health_types(self) -> list[HealthType]:
        return [HealthType("hydration", services.save_health, services.forget_health)]

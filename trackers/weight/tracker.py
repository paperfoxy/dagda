from __future__ import annotations

import re
from datetime import time

from django.urls import reverse
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent.amounts import was_typed
from agent.contract import (
    EntryRecord,
    HealthType,
    Tool,
    ToolContext,
    ToolResult,
    Tracker,
    Widget,
)
from agent.dates import resolve_date
from agent.prompts import DATE_WORDS, LEAVE_BLANK, LEAVE_BLANK_RULE, TIME_WORDS
from dagda import days
from journal.revisions import keep
from trackers.weight import services
from trackers.weight.models import WeighIn

UNIT = 'The unit the person used: "kg", "lb", or "st" (stone, with any extra pounds in pounds)'

# The optional body composition numbers the gym's FitQuest scales give.
EXTRAS = {
    "fat_kg": "Body fat in kg, if given in kg",
    "fat_pct": "Body fat in %, if given as a percentage",
    "muscle_kg": "Muscle mass in kg",
    "water_pct": "Total body water (H2O), %",
    "water_intra_pct": "Intracellular water, %",
    "water_extra_pct": "Extracellular water, %",
    "metabolic_age": "Metabolic age in years",
    "metabolic_rate_kcal": "Metabolic rate (resting kcal a day)",
}


def _check_time(value: str | None) -> str | None:
    if value is not None and not re.fullmatch(r"\d{1,2}:\d{2}", value):
        raise ValueError("time must look like 07:30")
    return value


class _Extras(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fat_kg: float | None = Field(default=None, ge=0, le=400, description=EXTRAS["fat_kg"])
    fat_pct: float | None = Field(default=None, ge=0, le=90, description=EXTRAS["fat_pct"])
    muscle_kg: float | None = Field(default=None, ge=0, le=200, description=EXTRAS["muscle_kg"])
    water_pct: float | None = Field(
        default=None, ge=0, le=100, description="Total body water (H2O) if given as a percentage"
    )
    water_kg: float | None = Field(
        default=None,
        ge=0,
        le=400,
        description="Total body water in kg, if given in kg. A bare number listed after "
        "others in kg is kg too",
    )
    water_intra_pct: float | None = Field(
        default=None, ge=0, le=100, description=EXTRAS["water_intra_pct"]
    )
    water_extra_pct: float | None = Field(
        default=None, ge=0, le=100, description=EXTRAS["water_extra_pct"]
    )
    metabolic_age: int | None = Field(
        default=None, ge=0, le=120, description=EXTRAS["metabolic_age"]
    )
    metabolic_rate_kcal: int | None = Field(
        default=None, ge=0, le=10000, description=EXTRAS["metabolic_rate_kcal"]
    )


class LogWeighInArgs(_Extras):
    weight: float = Field(gt=0, le=900, description="The weight as the person gave it")
    unit: str = Field(default="kg", description=UNIT)
    pounds: float = Field(default=0, ge=0, lt=14, description="Extra pounds after stone")
    date: str = Field(default="today", description=DATE_WORDS)
    time: str | None = Field(
        default=None, description=f"{TIME_WORDS}. Leave out unless the person says when"
    )
    notes: str = Field(default="", description="Anything else the person said about it")

    @field_validator("time")
    @classmethod
    def _time(cls, value: str | None) -> str | None:
        return _check_time(value)


class FindWeighInsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int = Field(default=90, ge=1, le=3650, description="Look back this many days")


class WeighInIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weigh_in_id: int = Field(description="The id from find_weigh_ins")


class UpdateWeighInArgs(_Extras):
    weigh_in_id: int = Field(description="The id from find_weigh_ins")
    weight: float | None = Field(default=None, gt=0, le=900, description="New weight")
    unit: str = Field(default="kg", description=UNIT)
    pounds: float = Field(default=0, ge=0, lt=14, description="Extra pounds after stone")
    date: str | None = Field(default=None, description=f"New day: {DATE_WORDS}")
    time: str | None = Field(default=None, description=f"New time: {TIME_WORDS}")
    notes: str | None = Field(default=None, description="New notes, replacing the old ones")
    clear: list[str] = Field(
        default_factory=list,
        description='Body composition fields to empty, e.g. ["fat_kg"]',
    )

    @field_validator("time")
    @classmethod
    def _time(cls, value: str | None) -> str | None:
        return _check_time(value)


def _parse_time(value: str | None) -> time | None:
    if not value:
        return None
    hours, minutes = (int(p) for p in value.split(":"))
    if hours > 23 or minutes > 59:
        raise ValueError("time is not a real time of day.")
    return time(hours, minutes)


def _untyped(ctx: ToolContext, args: BaseModel) -> str | None:
    """The first number in the call the person never typed, by field name. Ben: ask,
    never invent; a weight or a body fat figure brigit made up is worse than none."""
    for name in ("weight", "pounds", "water_kg", *EXTRAS):
        value = getattr(args, name, None)
        if value is None or (name == "pounds" and not value):
            continue
        if not was_typed(ctx, value):
            return name
    return None


def _water_pct(args: _Extras, weight_kg: float) -> None:
    """Body water given in kg, as the % Dagda keeps. A number typed with kg was once saved
    as a percentage, because there was nowhere to put it (Ben's log, 15 Dec)."""
    if args.water_kg is not None:
        if args.water_kg >= weight_kg:
            raise ValueError("water_kg is more than the whole weight. Is it a percentage?")
        args.water_pct = round(args.water_kg / weight_kg * 100, 1)
    elif args.water_pct is not None:
        fat = args.fat_pct or (args.fat_kg or 0) / weight_kg * 100
        # Fat holds almost no water, and the rest of the body is about 73% water.
        if fat and args.water_pct > 0.9 * (100 - fat):
            raise ValueError(
                f"{args.water_pct:g}% water can't be right with {fat:.0f}% fat. A number listed "
                "with others in kg is kg: send it as water_kg."
            )


def _refuse(name: str) -> ToolResult:
    return ToolResult(
        False,
        f"{name} = a number the person never typed. Only save numbers they gave. If "
        "the weight itself is missing, call ask_user for it; leave other numbers out.",
    )


def _apply_extras(weigh_in: WeighIn, args: _Extras) -> None:
    for name in EXTRAS:
        value = getattr(args, name)
        if value is None:
            continue
        if name == "fat_pct":
            weigh_in.fat_kg = round(weigh_in.weight_kg * value / 100, 1)
        else:
            setattr(weigh_in, name, value)


def _get(weigh_in_id: int) -> WeighIn:
    weigh_in = WeighIn.objects.filter(pk=weigh_in_id).first()
    if weigh_in is None:
        raise ValueError(f"No weigh-in has id {weigh_in_id}. Use find_weigh_ins to get the id.")
    return weigh_in


def _with_id(weigh_in: WeighIn) -> str:
    return f"[id {weigh_in.pk}] {services.describe(weigh_in)}"


def _log_weigh_in(ctx: ToolContext, args: LogWeighInArgs) -> ToolResult:
    missing = _untyped(ctx, args)
    if missing:
        return _refuse(missing)
    _water_pct(args, services.to_kg(args.weight, args.unit, args.pounds))
    day = resolve_date(args.date, ctx.today)
    at = _parse_time(args.time)
    if at is not None:
        measured = days.at_on(day, at)
    elif day == ctx.today:
        measured = ctx.entered_at  # no time: weighed when it was typed
    else:
        measured = days.at_on(day, time(12, 0))
    phone = services.same_go(measured, typed=False)
    if phone is not None:
        # The scales already sent this go to the phone: its weight wins, and the body
        # composition typed here joins it (review 4) rather than a second weigh-in.
        _apply_extras(phone, args)
        if args.notes and not phone.notes:
            phone.notes = args.notes
        phone.save()
        return ToolResult(
            True,
            f"The phone already has this weigh-in; added what was typed to it: {_with_id(phone)}",
            {"weigh_in_id": phone.pk},
        )
    weigh_in = WeighIn(
        user=ctx.entry.user if ctx.entry else None,
        measured_at=measured.replace(second=0, microsecond=0),
        weight_kg=round(services.to_kg(args.weight, args.unit, args.pounds), 2),
        notes=args.notes,
        source_entry=ctx.entry,
    )
    _apply_extras(weigh_in, args)
    weigh_in.save()
    return ToolResult(True, f"Logged {services.describe(weigh_in)}", {"weigh_in_id": weigh_in.pk})


def _find_weigh_ins(ctx: ToolContext, args: FindWeighInsArgs) -> ToolResult:
    found = services.recent(ctx.today, args.days)
    if not found:
        return ToolResult(True, f"No weigh-ins in the last {args.days} days.")
    return ToolResult(
        True,
        f"{len(found)} weigh-in{'' if len(found) == 1 else 's'}, newest first.",
        {"weigh_ins": [_with_id(w) for w in found]},
    )


def _delete_weigh_in(ctx: ToolContext, args: WeighInIdArgs) -> ToolResult:
    weigh_in = _get(args.weigh_in_id)
    description = services.describe(weigh_in)
    keep(ctx, weigh_in, label=f"Deleted: {description}")
    weigh_in.delete()
    return ToolResult(True, f"Deleted {description}", {"weigh_in_id": args.weigh_in_id})


def _update_weigh_in(ctx: ToolContext, args: UpdateWeighInArgs) -> ToolResult:
    weigh_in = _get(args.weigh_in_id)
    missing = _untyped(ctx, args)
    if missing:
        return _refuse(missing)
    unknown = [name for name in args.clear if name not in EXTRAS or name == "fat_pct"]
    if unknown:
        raise ValueError(f"clear takes body composition fields only, not {unknown[0]}.")
    keep(ctx, weigh_in, label=f"Changed: {services.describe(weigh_in)}")
    local = timezone.localtime(weigh_in.measured_at)
    if args.date is not None or args.time is not None:
        day = resolve_date(args.date, ctx.today) if args.date else days.day_of(local)
        weigh_in.measured_at = days.at_on(day, _parse_time(args.time) or local.time())
    if args.weight is not None:
        weigh_in.weight_kg = round(services.to_kg(args.weight, args.unit, args.pounds), 2)
    _water_pct(args, weigh_in.weight_kg)
    _apply_extras(weigh_in, args)
    for name in args.clear:
        setattr(weigh_in, name, None)
    if args.notes is not None:
        weigh_in.notes = args.notes
    weigh_in.save()
    return ToolResult(True, f"Updated {_with_id(weigh_in)}", {"weigh_in_id": weigh_in.pk})


class WeightTracker(Tracker):
    slug = "weight"
    name = "Weight"
    version = "0.8.2"
    icon = "scales"
    dashboard_order = 40
    description = (
        "Body weight from weighing yourself, and body composition from scales: body fat, "
        "muscle mass, body water, metabolic age and rate. Never food weights or weights "
        "lifted at the gym."
    )
    analyse_hint = "one task per weigh-in, with all its numbers."

    def dashboard_widget(self, request, today) -> Widget:
        """The Body card: the 12-week weight chart, then last night, this week's sleep
        average and the 4-week weight change."""
        from trackers.activity.page import week_start
        from trackers.sleep import services as sleep_services
        from trackers.weight import body

        profile = body.profile()
        return Widget(
            template="weight/_widget.html",
            url=reverse("body"),
            period="12 wks",
            title="Body",
            icon="person",
            context={
                "weight": body.weight(today, profile.height_cm if profile else None),
                # Only a night that ended today counts as "last night" (review 4).
                "last": sleep_services.on(today),
                "url": reverse("body"),
                "sleep_avg": body.sleep(week_start(today), today, 8)["avg"],
            },
        )

    fallback_choice = LEAVE_BLANK
    fallback_rule = LEAVE_BLANK_RULE
    guidance = """Weight rules:
- Weigh-ins are found by id: find_weigh_ins shows each one as [id N]."""
    change_guidance = """- Save only numbers the person typed; never estimate any of them. \
Pass the weight in the unit they used (kg, lb, or st with extra pounds: "13st 2" is \
weight 13, unit st, pounds 2). Dagda converts.
- If the person mentions weighing themselves but gives no weight, call ask_user for it. \
If they answer "Leave it blank", log nothing: a weigh-in needs its weight.
- Body composition is optional: pass only the numbers they gave (fat as kg or %, \
muscle kg, total water as kg or %, intra and extracellular water %, metabolic age, \
metabolic rate kcal). \
Never ask for the ones they left out. BMI is worked out by Dagda; don't save it.
- No time given: leave time out (Dagda takes it as when they typed it).
- To correct or delete a weigh-in, call find_weigh_ins first, then update_weigh_in or \
delete_weigh_in."""

    def metrics(self):
        from trackers.weight.metrics import metrics

        return metrics()

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="log_weigh_in",
                description="Record a weigh-in: body weight, plus any body composition given.",
                args=LogWeighInArgs,
                handler=_log_weigh_in,
            ),
            Tool(
                name="update_weigh_in",
                description="Change a weigh-in's weight, time, body composition or notes.",
                args=UpdateWeighInArgs,
                handler=_update_weigh_in,
            ),
            Tool(
                name="delete_weigh_in",
                description="Delete a weigh-in, by id.",
                args=WeighInIdArgs,
                handler=_delete_weigh_in,
            ),
            Tool(
                name="find_weigh_ins",
                description="List recent weigh-ins with their ids, newest first.",
                args=FindWeighInsArgs,
                handler=_find_weigh_ins,
                kind="read",
            ),
        ]

    def context(self, ctx: ToolContext) -> str:
        last = services.latest()
        return f"Last weigh-in: {services.describe(last)}" if last else ""

    def entry_records(self, entry) -> list[EntryRecord]:
        url = reverse("body")
        return [
            EntryRecord(services.describe(w), url)
            for w in WeighIn.objects.filter(source_entry=entry)
        ]

    def undo_entry(self, entry) -> int:
        return services.undo_entry(entry)

    def claim_records(self, entry, job) -> None:
        services.claim_records(entry, job)

    def undo_job(self, job) -> int:
        return services.undo_job(job)

    def health_types(self) -> list[HealthType]:
        # weight first: body_fat and basal_metabolic_rate join the weigh-in it saved
        return [
            HealthType("weight", services.save_health, services.forget_health),
            HealthType("body_fat", services.save_body_fat),
            HealthType("basal_metabolic_rate", services.save_metabolic_rate),
        ]

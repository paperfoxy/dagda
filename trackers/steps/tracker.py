from __future__ import annotations

from django.urls import reverse
from pydantic import BaseModel, ConfigDict, Field

from agent.amounts import typed_numbers
from agent.contract import EntryRecord, HealthType, Tool, ToolContext, ToolResult, Tracker
from agent.dates import resolve_date
from agent.prompts import DATE_WORDS, LEAVE_BLANK, LEAVE_BLANK_RULE
from journal.revisions import keep
from trackers.steps import services
from trackers.steps.models import StepDay


class LogStepsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = Field(gt=0, le=200000, description="The day's step total, as given")
    date: str = Field(default="today", description=DATE_WORDS)


class FindStepsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int = Field(default=14, ge=1, le=365, description="Look back this many days")


class StepDayIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_day_id: int = Field(description="The id from find_steps")


def _typed(ctx: ToolContext, count: int) -> bool:
    """The count, or it in thousands ("8.5k", "8.5 thousand"), is a number the person typed."""
    numbers = typed_numbers(ctx)
    return numbers is None or any(round(n) == count or round(n * 1000) == count for n in numbers)


def _log_steps(ctx: ToolContext, args: LogStepsArgs) -> ToolResult:
    if not _typed(ctx, args.count):
        return ToolResult(
            False, "That step count is not one the person gave. Call ask_user for it."
        )
    day = resolve_date(args.date, ctx.today)
    synced = StepDay.objects.filter(day=day, source=StepDay.Source.DEVICE).first()
    if synced:
        # Ben: synced data takes precedence; a typed total would never show.
        return ToolResult(
            True,
            f"Not saved: the phone already sent {synced.count:,} steps for {day:%a %d %b}, "
            "and the phone's count wins. Tell the person they can set the day's total by "
            "hand on the Steps page.",
        )
    old = StepDay.objects.filter(day=day, source=StepDay.Source.TYPED).first()
    if old is not None:  # a new total replaces it: undo brings the old one back (Q4)
        keep(ctx, old, label=f"Replaced: {services.describe(old)}")
    row, _ = StepDay.objects.update_or_create(
        day=day,
        source=StepDay.Source.TYPED,
        defaults={
            "count": args.count,
            "user": ctx.entry.user if ctx.entry else None,
            "source_entry": ctx.entry,
            "source_job": None,
        },
    )
    return ToolResult(True, f"Logged {services.describe(row)}", {"step_day_id": row.pk})


def _find_steps(ctx: ToolContext, args: FindStepsArgs) -> ToolResult:
    found = services.recent(ctx.today, args.days)
    if not found:
        return ToolResult(True, f"No step totals in the last {args.days} days.")
    return ToolResult(
        True,
        f"{len(found)} step total{'' if len(found) == 1 else 's'}, newest first.",
        {"steps": [f"[id {r.pk}] {services.describe(r)}" for r in found]},
    )


def _delete_steps(ctx: ToolContext, args: StepDayIdArgs) -> ToolResult:
    row = StepDay.objects.filter(pk=args.step_day_id).first()
    if row is None:
        raise ValueError(f"No step total has id {args.step_day_id}. Use find_steps.")
    if row.source != StepDay.Source.TYPED:
        return ToolResult(False, "That total came from the phone; only typed ones can be deleted.")
    description = services.describe(row)
    keep(ctx, row, label=f"Deleted: {description}")
    row.delete()
    return ToolResult(True, f"Deleted {description}", {"step_day_id": args.step_day_id})


class StepsTracker(Tracker):
    slug = "steps"
    name = "Steps"
    version = "0.8.0"
    icon = "footprints"
    dashboard_order = 55
    description = (
        'A day\'s step count ("8,500 steps today"). Not walks with a length or distance: '
        "those are Out and about."
    )
    analyse_hint = "one task per day's step total."
    fallback_choice = LEAVE_BLANK
    fallback_rule = LEAVE_BLANK_RULE
    guidance = """Steps rules:
- Step totals are found by id: find_steps shows each one as [id N]."""
    change_guidance = """- log_steps sets the day's TOTAL; logging again for the same day replaces \
it. "8.5k" is 8500. Never estimate steps from a walk.
- No count given: call ask_user for it. If they answer "Leave it blank", log nothing.
- To correct a total, log the new one for that day. To remove one, find_steps then \
delete_steps."""

    def metrics(self):
        from trackers.steps.metrics import metrics

        return metrics()

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="log_steps",
                description="Set a day's step total.",
                args=LogStepsArgs,
                handler=_log_steps,
            ),
            Tool(
                name="delete_steps",
                description="Delete a typed step total, by id.",
                args=StepDayIdArgs,
                handler=_delete_steps,
            ),
            Tool(
                name="find_steps",
                description="List recent step totals with their ids, newest first.",
                args=FindStepsArgs,
                handler=_find_steps,
                kind="read",
            ),
        ]

    def context(self, ctx: ToolContext) -> str:
        today = services.on(ctx.today)
        return f"Steps today so far: {today:,}" if today is not None else ""

    def entry_records(self, entry) -> list[EntryRecord]:
        return [
            EntryRecord(services.describe(r), reverse("steps:day", args=[r.day.isoformat()]))
            for r in StepDay.objects.filter(source_entry=entry)
        ]

    def undo_entry(self, entry) -> int:
        return services.undo_entry(entry)

    def claim_records(self, entry, job) -> None:
        services.claim_records(entry, job)

    def undo_job(self, job) -> int:
        return services.undo_job(job)

    def health_types(self) -> list[HealthType]:
        return [HealthType("steps", services.save_health, services.forget_health, timed=True)]

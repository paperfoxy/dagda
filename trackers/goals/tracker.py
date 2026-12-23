"""Goals as a tracker (Phase 9, 0.9.5): brigit sets, stops and reads goals from typed
entries ("aim for 160 g protein from Monday", "lose 4 kg by 1 April", "today's a rest
day"). Progress stays plain Python (trackers/goals/progress.py)."""

from __future__ import annotations

from django.urls import reverse
from pydantic import BaseModel, ConfigDict, Field

from agent.amounts import was_typed
from agent.contract import EntryRecord, Tool, ToolContext, ToolResult, Tracker
from agent.dates import resolve_date, resolve_event_date
from agent.prompts import DATE_WORDS, LEAVE_BLANK, LEAVE_BLANK_RULE
from journal.revisions import keep
from trackers.goals import progress, services
from trackers.goals.models import Goal, RestDay

GOAL_WORDS = (
    "Which goal, by key: kcal, protein, carbs, fat, water (ml), steps, active_min, "
    "kcal_burned, gym_visits (a week), sleep (hours), weight (kg, needs by_date)"
)


class SetGoalArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal: str = Field(description=GOAL_WORDS)
    target: float = Field(
        gt=0, le=100000, description="The number the person typed, in the goal's unit"
    )
    from_date: str = Field(
        default="today", description="When it starts: today, a coming weekday or YYYY-MM-DD"
    )
    by_date: str | None = Field(
        default=None, description="Weight only: the date to reach it by (e.g. 2027-04-01)"
    )


class StopGoalArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal: str = Field(description=GOAL_WORDS)


class RestDayArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str = Field(default="today", description=DATE_WORDS)
    rest: bool = Field(default=True, description="False to undo a rest day")
    note: str = Field(default="", max_length=200, description="Why, if they said (ill, away)")


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _metric(key: str):
    m = services.metric(key.strip().lower())
    if m is None:
        raise ValueError(f"No goal called {key!r}. {GOAL_WORDS}.")
    return m


def _describe(goal: Goal, m) -> str:
    if goal.period == Goal.Period.BY:
        return f"{m.label}: {goal.target:g} {m.unit} by {goal.due:%d %b %Y}"
    per = "a week" if goal.period == Goal.Period.WEEK else "a day"
    return f"{m.label}: {goal.get_direction_display()} {goal.target:g} {m.unit} {per}"


def _set_goal(ctx: ToolContext, args: SetGoalArgs) -> ToolResult:
    m = _metric(args.goal)
    # Like every amount brigit saves: only a number the person typed (a goal is theirs).
    if not was_typed(ctx, args.target):
        return ToolResult(
            False, "The person typed no such number. Call ask_user for the target they want."
        )
    start = resolve_event_date(args.from_date, ctx.today)
    if start < ctx.today:
        return ToolResult(False, "A goal starts today or later; earlier days keep theirs.")
    due = None
    if m.key == "weight":
        if not args.by_date:
            return ToolResult(False, "A weight goal needs a date to reach it by. Call ask_user.")
        due = resolve_event_date(args.by_date, ctx.today)
    keep(ctx, Goal.objects.filter(metric=m.key), label=f"Goal changed: {m.label}")
    goal = services.set_goal(
        m.key,
        args.target,
        from_day=start,
        due=due,
        source_entry=ctx.entry,
        source_job=getattr(ctx, "job", None),
    )
    when = "from today" if start == ctx.today else f"from {start:%a %d %b}"
    return ToolResult(True, f"Goal set {when}: {_describe(goal, m)}.", {"goal_id": goal.pk})


def _stop_goal(ctx: ToolContext, args: StopGoalArgs) -> ToolResult:
    m = _metric(args.goal)
    keep(ctx, Goal.objects.filter(metric=m.key), label=f"Goal stopped: {m.label}")
    services.stop_goal(m.key, ctx.today)
    after = services.goal_on(m.key, ctx.today)
    back = f" Back to the usual {_describe(after, m)}." if after else ""
    return ToolResult(True, f"Stopped the {m.label.lower()} goal.{back}")


def _rest_day(ctx: ToolContext, args: RestDayArgs) -> ToolResult:
    day = resolve_date(args.date, ctx.today)
    keep(ctx, RestDay.objects.filter(day=day), label=f"Rest day {day:%a %d %b}")
    services.set_rest(day, args.rest, args.note, source_entry=ctx.entry if args.rest else None)
    word = "is a rest day: goals skip it" if args.rest else "counts again"
    return ToolResult(True, f"{day:%a %d %b} {word}.")


def _find_goals(ctx: ToolContext, args: NoArgs) -> ToolResult:
    lines = []
    for key, m in services.metrics().items():
        goal = services.goal_on(key, ctx.today)
        if goal is None:
            continue
        line = _describe(goal, m)
        if goal.period == Goal.Period.BY:
            from trackers.goals.weight import outlook

            look = outlook(goal, ctx.today)
            line += f" ({look['state'].replace('_', ' ')})"
        else:
            streak = progress.streaks(key, ctx.today)
            line += f" (streak {streak['current']}, best {streak['best']})"
        lines.append(line)
    return ToolResult(True, f"{len(lines)} goals.", {"goals": lines})


class GoalsTracker(Tracker):
    slug = "goals"
    name = "Goals"
    version = "0.1.1"
    icon = "target"
    always_on = True  # every page reads goals, so DAGDA_TRACKERS can't switch it off
    description = (
        "Setting, changing or stopping goals and targets (calories, protein, carbs, fat, "
        "water, steps, active minutes, calories burned, gym visits a week, sleep, a target "
        "weight by a date) and marking rest days. Not logging food, drink or exercise."
    )
    analyse_hint = "one task per entry, with every goal in it."
    fallback_choice = LEAVE_BLANK
    fallback_rule = LEAVE_BLANK_RULE
    guidance = """Goals rules:
- Goals hold from a day on; earlier days keep the goal they had."""
    change_guidance = """- set_goal takes only a number the person typed. "Aim for 160g \
protein": goal protein, target 160. "10k steps": target 10000. Never pick a target yourself.
- kcal, carbs and fat are "at most"; the rest "at least". Weight is a target by a date: \
"get to 80kg by April" needs by_date; ask the day if they gave only a month.
- "Lose 4 kg by June" is a target weight: call find_goals or ask for their weight if you \
need it, never work it out from a guess.
- "Today's a rest day", "I'm ill, skip today": rest_day. Rest days aren't \
judged (sleep and water still are).
- "Stop the weight goal", "drop the protein goal": stop_goal."""

    def tools(self) -> list[Tool]:
        return [
            Tool("set_goal", "Set or change a goal from a day on.", SetGoalArgs, _set_goal),
            Tool(
                "stop_goal",
                "Stop a goal (back to the usual one, if any).",
                StopGoalArgs,
                _stop_goal,
            ),
            Tool("rest_day", "Mark a day as a rest day, or undo one.", RestDayArgs, _rest_day),
            Tool(
                "find_goals",
                "List the current goals with streaks.",
                NoArgs,
                _find_goals,
                kind="read",
            ),
        ]

    def context(self, ctx: ToolContext) -> str:
        found = _find_goals(ctx, NoArgs()).data.get("goals", [])
        return "Current goals: " + "; ".join(found) if found else ""

    def entry_records(self, entry) -> list[EntryRecord]:
        url = reverse("goals:page")
        found = services.metrics()
        out = [
            EntryRecord(_describe(g, found[g.metric]), url)
            for g in Goal.objects.filter(source_entry=entry)
            if g.metric in found
        ]
        out += [
            EntryRecord(f"Rest day {r.day:%a %d %b}", url)
            for r in RestDay.objects.filter(source_entry=entry)
        ]
        return out

    def undo_entry(self, entry) -> int:
        a, _ = Goal.objects.filter(source_entry=entry).delete()
        b, _ = RestDay.objects.filter(source_entry=entry).delete()
        return a + b

    def claim_records(self, entry, job) -> None:
        Goal.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)
        RestDay.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)

    def undo_job(self, job) -> int:
        a, _ = Goal.objects.filter(source_job=job).delete()
        b, _ = RestDay.objects.filter(source_job=job).delete()
        return a + b

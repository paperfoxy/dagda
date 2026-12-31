"""Goals as a tracker (Phase 9, 0.9.5): brigit sets, stops and reads goals from typed
entries ("aim for 160 g protein from Monday", "lose 4 kg by 1 April", "today's a rest
day"). Progress stays plain Python (trackers/goals/progress.py)."""

from __future__ import annotations

import re

from django.urls import reverse
from pydantic import BaseModel, ConfigDict, Field

from agent.amounts import typed_text, typed_volume, was_typed
from agent.contract import EntryRecord, Tool, ToolContext, ToolResult, Tracker
from agent.dates import resolve_date, resolve_event_date
from agent.prompts import DATE_WORDS, LEAVE_BLANK, LOG_NOTHING_RULE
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
        gt=0,
        le=100000,
        description="The number the person gave, in the goal's unit (3 litres is 3000)",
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

    date: str = Field(
        default="today", description=f"{DATE_WORDS}; or tomorrow, the 14th, 14 Jan for one to come"
    )
    rest: bool = Field(default=True, description="False to undo a rest day")
    note: str = Field(default="", max_length=200, description="Why, if they said (ill, away)")


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


_THOUSANDS = re.compile(r"(\d+(?:\.\d+)?)\s*(?:k|thousand)\b")
_BODY_WEIGHT = re.compile(
    r"(\d+(?:\.\d+)?)\s*(st|stones?|lbs?|pounds?)\b(?:\s*(\d+(?:\.\d+)?)(?!\s*(?:kg|st))\b)?"
)


def _target_typed(ctx: ToolContext, key: str, target: float) -> bool:
    """Whether the target is a number they typed, or that number in the goal's own unit:
    "10k steps" is 10000, "3 litres" is 3000 ml and "12 stone" is 76.2 kg."""
    text = typed_text(ctx)
    if text is None or was_typed(ctx, target):
        return True
    if key == "water":
        return typed_volume(ctx, target)
    if key == "weight":
        from trackers.weight.services import to_kg

        found = []
        for value, unit, pounds in _BODY_WEIGHT.findall(text):
            if unit.startswith("st"):
                found += [to_kg(float(value), "st", float(p)) for p in {pounds or 0, 0}]
            else:
                found.append(to_kg(float(value), "lb"))
        return any(abs(target - kg) <= 0.1 for kg in found)
    return any(abs(target - float(n) * 1000) < 0.5 for n in _THOUSANDS.findall(text))


def _rest_date(words: str, today):
    """The day of a rest day: past ones as everywhere else, and ones still to come."""
    try:
        return resolve_date(words, today)
    except ValueError:
        return resolve_event_date(words, today)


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
    if not _target_typed(ctx, m.key, args.target):
        return ToolResult(
            False,
            "That target is not a number the person gave. Call ask_user for the target they "
            "want. For a weight to lose, ask what weight they want to reach.",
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
    day = _rest_date(args.date, ctx.today)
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
    version = "0.1.4"
    icon = "target"
    always_on = True  # every page reads goals, so DAGDA_TRACKERS can't switch it off
    description = (
        "Setting, changing or stopping goals and targets (calories, protein, carbs, fat, "
        "water, steps, active minutes, calories burned, gym visits a week, sleep, a target "
        "weight by a date) and marking rest days. Not logging food, drink or exercise."
    )
    analyse_hint = "one task per entry, with every goal in it."
    fallback_choice = LEAVE_BLANK
    fallback_rule = LOG_NOTHING_RULE
    guidance = """Targets they set for themselves, and rest days. Food, drink and exercise go to \
their own trackers.
- A goal holds from a day on. Earlier days keep the goal they had."""
    change_guidance = """What has to hold:
- The target is a number they gave. Never pick one for them.
How it works:
- The target goes in as the goal's own unit: "160g protein" is goal protein, target 160; "10k \
steps" is 10000; "3 litres of water" is 3000; "12 stone" is 76.2.
- kcal, carbs and fat are "at most", the rest "at least".
- A weight goal has a date: "get to 80kg by April" needs by_date, so ask for the day if they gave \
only a month.
- "Lose 4 kg by June" doesn't say the weight to reach, so ask for it. Their last weigh-in less \
the 4 kg makes a good choice to offer.
- "Today's a rest day" or "I'm ill, skip today" is rest_day. Sleep and water still count that \
day; the other goals skip it.
- "Drop the protein goal" is stop_goal."""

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

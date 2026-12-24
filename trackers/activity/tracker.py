from __future__ import annotations

import re
from datetime import time, timedelta

from django.urls import reverse
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent.amounts import _answers, _entry_text, chose_estimate, gave_numbers, told_before
from agent.contract import EntryRecord, HealthType, Tool, ToolContext, ToolResult, Tracker, Widget
from agent.dates import resolve_date
from agent.prompts import DATE_WORDS, TIME_WORDS
from dagda import days
from journal.revisions import keep
from trackers.activity import pace, services
from trackers.activity.models import Activity, normalise_kind

KIND = (
    'What it was, short and lower case: "walk", "run", "bike ride", "hike", "climbing", '
    '"bubble football", or "out and about" for time spent walking around town. Reuse a '
    "known kind when it is the same thing. If you don't know what it was, use their own word."
)
EFFORT = "easy, moderate or hard; only if the person says how hard it felt"


def _check_time(value: str | None) -> str | None:
    if value is not None and not re.fullmatch(r"\d{1,2}:\d{2}", value):
        raise ValueError("start_time must look like 14:30")
    return value


class LogActivityArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str = Field(min_length=1, description=KIND)
    date: str = Field(default="today", description=DATE_WORDS)
    start_time: str | None = Field(
        default=None,
        description=f"{TIME_WORDS}. Leave out unless the person says when it started",
    )
    duration_minutes: float | None = Field(
        default=None, gt=0, le=1440, description="How long it lasted, if given"
    )
    end_time: str | None = Field(
        default=None,
        description=f"{TIME_WORDS}. With start_time, instead of duration_minutes",
    )
    distance_km: float | None = Field(default=None, gt=0, le=1000, description="Only if given")
    effort: str | None = Field(default=None, description=EFFORT)
    notes: str = Field(default="", description="Anything else the person said about it")

    @field_validator("start_time", "end_time")
    @classmethod
    def _time(cls, value: str | None) -> str | None:
        return _check_time(value)


class FindActivitiesArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str | None = Field(default=None, description=f"Only this day: {DATE_WORDS}")
    days: int = Field(
        default=14, ge=1, le=120, description="Look back this many days (ignored with date)"
    )
    kind: str | None = Field(default=None, description='Only this kind, e.g. "walk"')


class ActivityIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    activity_id: int = Field(description="The id from find_activities")


class UpdateActivityArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    activity_id: int = Field(description="The id from find_activities")
    kind: str | None = Field(default=None, description="New kind")
    date: str | None = Field(default=None, description=f"New day: {DATE_WORDS}")
    start_time: str | None = Field(default=None, description=f"New start time: {TIME_WORDS}")
    duration_minutes: float | None = Field(default=None, gt=0, le=1440)
    distance_km: float | None = Field(
        default=None, ge=0, le=1000, description="New distance; 0 clears it"
    )
    effort: str | None = Field(default=None, description=EFFORT)
    notes: str | None = Field(default=None, description="New notes, replacing the old ones")

    @field_validator("start_time")
    @classmethod
    def _time(cls, value: str | None) -> str | None:
        return _check_time(value)


def _parse_time(value: str | None) -> time | None:
    if not value:
        return None
    hours, minutes = (int(p) for p in value.split(":"))
    if hours > 23 or minutes > 59:
        raise ValueError("start_time is not a real time of day.")
    return time(hours, minutes)


def _effort(value: str | None) -> str:
    value = (value or "").strip().lower()
    if value and value not in Activity.Effort.values:
        raise ValueError("effort must be easy, moderate or hard.")
    return value


def _get(activity_id: int) -> Activity:
    activity = Activity.objects.filter(pk=activity_id).first()
    if activity is None:
        raise ValueError(f"No activity has id {activity_id}. Use find_activities to get the id.")
    return activity


def _with_id(activity: Activity) -> str:
    return f"[id {activity.pk}] {services.describe(activity)}"


KIND_CHECK = "Check the kind"
_ON_THE_MOVE = re.compile(
    r"\b(?:walk|stroll|wander|hik|ramble|hill|munro|run|ran\b|jog|parkrun|rid|rode\b|bik|cycl"
    r"|commut|dog)",
    re.IGNORECASE,
)


def _moved(ctx: ToolContext) -> bool:
    """Whether they said anything about going on foot or by bike."""
    said = " ".join([_entry_text(ctx), *_answers(ctx)]) if ctx.entry is not None else "walk"
    return bool(_ON_THE_MOVE.search(said))


def _unknown_kind(ctx: ToolContext, args: LogActivityArgs) -> bool:
    """Whether brigit called something a walk (or run, hike, ride) that they didn't. Dagda
    then adds a distance: a day at the forge was a 32 km walk (entry 85). Raised once."""
    if ctx.entry is None or args.distance_km or told_before(ctx, KIND_CHECK):
        return False
    if not pace.is_paced(normalise_kind(args.kind)):
        return False
    return not _moved(ctx)


def _log_activity(ctx: ToolContext, args: LogActivityArgs) -> ToolResult:
    if _unknown_kind(ctx, args):
        return ToolResult(
            False,
            f'{KIND_CHECK}: they didn\'t say "{args.kind}". Any words of theirs can be the '
            "kind, whatever it was, so there's no need to ask. Call log_activity again with "
            "the kind you mean.",
        )
    if not gave_numbers(ctx):
        # Ben: ask, never invent. With no number anywhere, the length is a guess.
        return ToolResult(
            False,
            "The person gave no length or distance, so either would be a guess. Call "
            "ask_user for how long it took (or how far, for a walk, hike, run or ride), "
            "with earlier results from find_activities as choices.",
        )
    if args.duration_minutes is None and args.start_time and args.end_time:
        start, end = _parse_time(args.start_time), _parse_time(args.end_time)
        minutes = (end.hour - start.hour) * 60 + end.minute - start.minute
        args.duration_minutes = minutes % (24 * 60) or None  # past midnight wraps round
    paced = pace.is_paced(normalise_kind(args.kind))
    if args.duration_minutes is None and not (paced and args.distance_km):
        what = "how long it took" if not paced else "how long it took or how far it was"
        return ToolResult(
            False,
            "An activity needs its length. If they gave a start and an end, send start_time "
            f"and end_time. Otherwise call ask_user for {what}, with earlier ones from "
            "find_activities as choices.",
        )
    entered = ctx.entered_at
    day = resolve_date(args.date, ctx.today)
    start = _parse_time(args.start_time)
    if start is not None:
        began = days.at_on(day, start)
    elif day == ctx.today:
        began = entered  # worked back below, once the length is known
    else:
        began = days.at_on(day, time(12, 0))
    activity = Activity(
        user=ctx.entry.user if ctx.entry else None,
        kind=args.kind,
        duration_s=round(args.duration_minutes * 60) if args.duration_minutes else None,
        distance_m=args.distance_km * 1000 if args.distance_km else None,
        effort=_effort(args.effort),
        notes=args.notes,
        source_entry=ctx.entry,
    )
    if chose_estimate(ctx):
        # The person tapped "Use your best estimate": what brigit gave is a guess, so
        # it shows with a ~ and the pace is not learned from it.
        activity.duration_estimated = activity.duration_s is not None
        activity.distance_estimated = activity.distance_m is not None
    # No distance is made up for something that may not have gone anywhere.
    estimated = pace.fill_in(activity) if args.distance_km or _moved(ctx) else ""
    if start is None and day == ctx.today:
        # No time given: it has just finished, so work back from when it was typed.
        began = entered - timedelta(seconds=activity.duration_s or 0)
        if days.day_of(began) != day:
            began = days.day_start(day)
    activity.started_at = began.replace(second=0, microsecond=0)
    activity.save()
    note = f" ({estimated})" if estimated else ""
    return ToolResult(
        True, f"Logged {services.describe(activity)}{note}", {"activity_id": activity.pk}
    )


def _find_activities(ctx: ToolContext, args: FindActivitiesArgs) -> ToolResult:
    on = resolve_date(args.date, ctx.today) if args.date else None
    found = services.recent(ctx.today, args.days, args.kind, on=on)
    if not found:
        when = f"on {on:%a %d %b %Y}" if on else f"in the last {args.days} days"
        return ToolResult(True, f"No activities {when}.")
    return ToolResult(
        True,
        f"{len(found)} activit{'y' if len(found) == 1 else 'ies'}.",
        {"activities": [_with_id(a) for a in found]},
    )


def _delete_activity(ctx: ToolContext, args: ActivityIdArgs) -> ToolResult:
    activity = _get(args.activity_id)
    description = services.describe(activity)
    keep(ctx, activity, activity.parts.all(), label=f"Deleted: {description}")
    activity.delete()
    return ToolResult(True, f"Deleted {description}", {"activity_id": args.activity_id})


def _update_activity(ctx: ToolContext, args: UpdateActivityArgs) -> ToolResult:
    activity = _get(args.activity_id)
    keep(ctx, activity, label=f"Changed: {services.describe(activity)}")
    local = timezone.localtime(activity.started_at)
    day = resolve_date(args.date, ctx.today) if args.date else days.day_of(local)
    start = _parse_time(args.start_time) or local.time()
    activity.started_at = days.at_on(day, start)
    if args.kind is not None:
        activity.kind = args.kind
    if args.duration_minutes is not None:
        activity.duration_s = round(args.duration_minutes * 60)
        activity.duration_estimated = False
    if args.distance_km is not None:
        activity.distance_m = args.distance_km * 1000 or None
        activity.distance_estimated = False
    # A value worked out from the old one is redone from the new one.
    if args.duration_minutes is not None and activity.distance_estimated:
        activity.distance_m, activity.distance_estimated = None, False
    if args.distance_km is not None and activity.duration_estimated:
        activity.duration_s, activity.duration_estimated = None, False
    if args.effort is not None:
        activity.effort = _effort(args.effort)
    if args.notes is not None:
        activity.notes = args.notes
    # Clearing a value on purpose (0) leaves it empty rather than estimating it back.
    cleared = args.duration_minutes == 0 or args.distance_km == 0
    estimated = "" if cleared else pace.fill_in(activity)
    activity.save()
    note = f" ({estimated})" if estimated else ""
    return ToolResult(True, f"Updated {_with_id(activity)}{note}", {"activity_id": activity.pk})


class ActivityTracker(Tracker):
    slug = "activity"
    name = "Out and about"
    version = "0.16.0"
    menu_url = "activity:activity_list"
    icon = "person-simple-hike"
    dashboard_order = 30
    description = (
        "Activity away from the gym: walks, runs, bike rides, hikes, climbing, sport and "
        "games, swimming, time out and about. Never anything at the gym, and never sets "
        "and reps or weights, even at home."
    )
    analyse_hint = "one task per activity."
    guidance = """Out and about rules:
- Activities are found by id: find_activities shows each one as [id N]."""
    change_guidance = """- Only activities away from the gym. Anything at the gym, or sets with \
weights, is not for this tracker.
- Distances are in km. Convert miles (1 mile = 1.609 km); "5k" is 5 km.
- Walks, hikes, runs and rides: if the person gave either how long or how far, log it \
with just that one and leave the other out. Dagda works out the other from their \
usual pace and marks it as an estimate. Never make up the missing one yourself. If \
they gave neither, call ask_user first, e.g. "How long was the walk, or how far?". If \
they answer "Use your best estimate", give a typical length from their earlier ones \
of that kind (Dagda marks it as an estimate).
- Any other activity needs its length. If the person did not say how long it took, \
call ask_user first, e.g. "How long was the football?".
- For a question's choices, call find_activities with that kind and days 90 and \
offer up to 3 of the person's earlier ones, written like "45 min" or "3.2 km".
- A vague answer such as "a couple of hours" or "most of the afternoon" is fine: turn \
it into minutes (120, 180).
- Set effort only when the person says how hard it felt ("easy", "tough", "knackered").
- To correct or delete an activity, call find_activities first (with date when the \
person names a day), then update_activity or delete_activity."""

    def metrics(self):
        from trackers.activity.metrics import metrics

        return metrics()

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="log_activity",
                description="Record an activity away from the gym (walk, ride, hike, sport).",
                args=LogActivityArgs,
                handler=_log_activity,
            ),
            Tool(
                name="update_activity",
                description=(
                    "Change an activity's kind, day, start, length, distance, effort or notes."
                ),
                args=UpdateActivityArgs,
                handler=_update_activity,
            ),
            Tool(
                name="delete_activity",
                description="Delete an activity, by id.",
                args=ActivityIdArgs,
                handler=_delete_activity,
            ),
            Tool(
                name="find_activities",
                description=(
                    "Find activities on a day, in the last few days or of one kind. Shows "
                    "each one's id, day, start, length, distance and effort."
                ),
                args=FindActivitiesArgs,
                handler=_find_activities,
                kind="read",
            ),
        ]

    def context(self, ctx: ToolContext) -> str:
        lines = []
        kinds = services.known_kinds()
        if kinds:
            lines.append("Known kinds: " + "; ".join(kinds))
        paces = pace.summary()
        if paces:
            lines.append("Usual pace: " + "; ".join(paces))
        last = services.recent(ctx.today, days=30)
        if last:
            lines.append("Last activity: " + services.describe(last[0]))
        return "\n".join(lines)

    def entry_records(self, entry) -> list[EntryRecord]:
        return [
            EntryRecord(services.describe(a), a.get_absolute_url())
            for a in Activity.objects.filter(source_entry=entry)
        ]

    def undo_entry(self, entry) -> int:
        return services.undo_entry(entry)

    def claim_records(self, entry, job) -> None:
        services.claim_records(entry, job)

    def undo_job(self, job) -> int:
        return services.undo_job(job)

    def dashboard_widget(self, request, today) -> Widget:
        """The Activity card: today's rings and the week's, with Gym and Out and about
        nested inside (Gym's card arrives in `inner`)."""
        from journal.models import body_weight_kg
        from trackers.activity import overview, page

        week = page.week_start(today)
        rings = overview.day_rings(week, today, body_weight_kg(request.user))
        focus = next(d for d in rings if d["today"])
        return Widget(
            template="activity/_widget.html",
            url=reverse("activity_overview"),
            period="Today",
            title="Activity",
            icon="heartbeat",
            wide=False,
            context={
                "heatmap": overview.heatmap(today, week),
                "focus": focus,
                "url": reverse("activity_overview"),
                "out_url": reverse("activity:activity_list"),
                "chart": page.week_chart(today, today)[:1],
                "stats": [m for m in page.week_stats(week, today) if m["key"] == "streak"],
            },
        )

    def tick(self, now) -> None:
        from trackers.activity import unknown

        unknown.join_recent(now)
        unknown.tick(now)

    def answer_local(self, clarification, text: str) -> str:
        from trackers.activity import unknown

        return unknown.answer(clarification, text)

    def health_types(self) -> list[HealthType]:
        # Watch sessions away from the gym; the Gym tracker takes the gym ones.
        return [HealthType("exercise", services.save_health, services.forget_health)]

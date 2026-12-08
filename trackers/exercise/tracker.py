from __future__ import annotations

import re
from datetime import date, time, timedelta

from django.urls import reverse
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent.amounts import gave_numbers
from agent.contract import EntryRecord, Tool, ToolContext, ToolResult, Tracker, Widget
from agent.dates import resolve_date
from agent.prompts import DATE_WORDS, LEAVE_BLANK, LEAVE_BLANK_RULE, TIME_WORDS
from dagda import days
from journal.revisions import keep, made
from trackers.exercise import services
from trackers.exercise.models import Set, Workout


class SetArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reps: int | None = Field(default=None, ge=0, le=1000)
    weight_kg: float | None = Field(default=None, ge=0, le=1000, description="Weight lifted, kg")
    distance_km: float | None = Field(default=None, ge=0, le=500, description="Only if given")
    duration_minutes: float | None = Field(
        default=None, ge=0, le=1440, description="Time for this set (cardio, planks), if given"
    )
    rpe: float | None = Field(default=None, ge=1, le=10, description="Effort 1-10, only if given")
    warmup: bool = Field(default=False, description="True for a warm-up set")


class ExerciseArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, description="Exercise name; reuse a known name if it matches.")
    sets: list[SetArgs] = Field(min_length=1, description="One item per set, in order.")


class LogWorkoutArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str = Field(default="today", description=DATE_WORDS)
    start_time: str | None = Field(
        default=None,
        description=f"{TIME_WORDS}. Leave out unless the person says when they trained",
    )
    name: str = Field(default="", description="Short workout title, e.g. 'Push day' or 'Treadmill'")
    duration_minutes: float | None = Field(
        default=None, ge=0, le=1440, description="Length of the whole workout, if known"
    )
    exercises: list[ExerciseArgs] = Field(min_length=1)
    notes: str = Field(default="", description="Anything else the person said about it")
    new_session: bool = Field(
        default=False,
        description="True only if the person says this is a separate workout from earlier that day",
    )
    at_home: bool = Field(
        default=False,
        description="True only if the person says they trained at home. Otherwise false: "
        "the gym is assumed",
    )

    @field_validator("start_time")
    @classmethod
    def _check_time(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"\d{1,2}:\d{2}", value):
            raise ValueError("start_time must look like 07:30")
        return value


class FindWorkoutsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str | None = Field(default=None, description=f"Only this day: {DATE_WORDS}")
    days: int = Field(
        default=14, ge=1, le=90, description="Look back this many days (ignored with date)"
    )
    exercise: str | None = Field(default=None, description="Only workouts with this exercise")


class WorkoutIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workout_id: int = Field(description="The id from find_workouts")


class UpdateWorkoutArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workout_id: int = Field(description="The id from find_workouts")
    name: str | None = Field(default=None, description="New title")
    date: str | None = Field(default=None, description=f"New day: {DATE_WORDS}")
    start_time: str | None = Field(default=None, description=f"New start time: {TIME_WORDS}")
    duration_minutes: float | None = Field(
        default=None, ge=0, le=1440, description="New length of the whole workout"
    )
    notes: str | None = Field(default=None, description="New notes, replacing the old ones")
    at_home: bool | None = Field(
        default=None, description="true if it was at home, false if it was at the gym"
    )

    @field_validator("start_time")
    @classmethod
    def _check_time(cls, value: str | None) -> str | None:
        return LogWorkoutArgs._check_time(value)


class ReplaceSetsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workout_id: int = Field(description="The id from find_workouts")
    exercise: ExerciseArgs = Field(description="The exercise with all its corrected sets")


class RemoveExerciseArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workout_id: int = Field(description="The id from find_workouts")
    exercise: str = Field(min_length=1, description="Exercise name as find_workouts shows it")


def _parse_time(value: str | None) -> time | None:
    if not value:
        return None
    hours, minutes = (int(p) for p in value.split(":"))
    if hours > 23 or minutes > 59:
        raise ValueError("start_time is not a real time of day.")
    return time(hours, minutes)


def _set_data(ex: ExerciseArgs) -> list[services.SetData]:
    return [
        services.SetData(
            reps=s.reps,
            weight_kg=s.weight_kg,
            distance_m=s.distance_km * 1000 if s.distance_km is not None else None,
            duration_s=round(s.duration_minutes * 60) if s.duration_minutes is not None else None,
            rpe=s.rpe,
            kind=Set.Kind.WARMUP if s.warmup else Set.Kind.NORMAL,
        )
        for s in ex.sets
    ]


def _get_workout(workout_id: int) -> Workout:
    workout = Workout.objects.filter(pk=workout_id).first()
    if workout is None:
        raise ValueError(f"No workout has id {workout_id}. Use find_workouts to get the id.")
    return workout


def _with_id(workout: Workout) -> str:
    return f"[id {workout.pk}] {services.describe_workout(workout)}"


def _log_workout(ctx: ToolContext, args: LogWorkoutArgs) -> ToolResult:
    if not gave_numbers(ctx):
        # Ben: ask, never invent. With no number anywhere, every rep, weight, distance
        # or time below would be made up.
        return ToolResult(
            False,
            "The person gave no numbers, so these sets would be a guess. Call ask_user for "
            "what is missing (sets, reps, weight; or distance and time), with earlier "
            "results from find_workouts as choices.",
        )
    # "today" is the day the entry was typed (Dagda's day, which may start at 5am),
    # even if the job runs after midnight.
    entered = ctx.entered_at
    day = resolve_date(args.date, ctx.today)
    start = _parse_time(args.start_time)
    if start is None and day == ctx.today:
        # No time given: the workout just finished when the entry was typed.
        minutes = args.duration_minutes or 0
        began = entered - timedelta(minutes=minutes)
        if days.day_of(began) == day:
            start = began.time().replace(second=0, microsecond=0)
    exercises = [(ex.name, _set_data(ex)) for ex in args.exercises]
    workout, created = services.log_workout(
        day=day,
        exercises=exercises,
        name=args.name,
        start_time=start,
        duration_seconds=round(args.duration_minutes * 60) if args.duration_minutes else None,
        notes=args.notes,
        source_entry=ctx.entry,
        user=ctx.entry.user if ctx.entry else None,
        now=entered,
        new_session=args.new_session,
        at_home=args.at_home,
    )
    verb = "Logged" if created else "Added to the session:"
    return ToolResult(
        True, f"{verb} {services.describe_workout(workout)}", {"workout_id": workout.pk}
    )


def _find_workouts(ctx: ToolContext, args: FindWorkoutsArgs) -> ToolResult:
    on = resolve_date(args.date, ctx.today) if args.date else None
    workouts = services.recent_workouts(ctx.today, args.days, args.exercise, on=on)
    if not workouts:
        when = f"on {on:%a %d %b %Y}" if on else f"in the last {args.days} days"
        return ToolResult(True, f"No workouts {when}.")
    lines = [_with_id(w) for w in workouts]
    return ToolResult(True, f"{len(workouts)} workout(s).", {"workouts": lines})


def _whole(workout: Workout) -> list:
    """A workout with its exercises and sets, to put back on undo (review 5, Q4)."""
    exercises = list(workout.exercises.all())
    return [workout, exercises, Set.objects.filter(workout_exercise__in=exercises)]


def _delete_workout(ctx: ToolContext, args: WorkoutIdArgs) -> ToolResult:
    workout = _get_workout(args.workout_id)
    description = services.describe_workout(workout)
    keep(ctx, *_whole(workout), label=f"Deleted: {description}")
    workout.delete()
    return ToolResult(True, f"Deleted {description}", {"workout_id": args.workout_id})


def _update_workout(ctx: ToolContext, args: UpdateWorkoutArgs) -> ToolResult:
    workout = _get_workout(args.workout_id)
    keep(ctx, workout, label=f"Changed: {services.describe_workout(workout)}")
    local = timezone.localtime(workout.started_at)
    day = resolve_date(args.date, ctx.today) if args.date else days.day_of(local)
    start = _parse_time(args.start_time) or local.time()
    workout.started_at = days.at_on(day, start)
    if args.name is not None:
        workout.name = args.name
    if args.notes is not None:
        workout.notes = args.notes
    if args.duration_minutes is not None:
        workout.duration_seconds = round(args.duration_minutes * 60) or None
    if args.at_home is not None:
        workout.at_home = args.at_home
    workout.save()
    return ToolResult(True, f"Updated {_with_id(workout)}", {"workout_id": workout.pk})


def _replace_sets(ctx: ToolContext, args: ReplaceSetsArgs) -> ToolResult:
    workout = _get_workout(args.workout_id)
    keep(ctx, *_whole(workout), label=f"Corrected: {services.describe_workout(workout)}")
    we = services.replace_sets(
        workout, args.exercise.name, _set_data(args.exercise), source_entry=ctx.entry
    )
    made(ctx, we.sets.exclude(source_entry=ctx.entry))  # kept by their first entry
    return ToolResult(True, f"Corrected {_with_id(workout)}", {"workout_id": workout.pk})


def _remove_exercise(ctx: ToolContext, args: RemoveExerciseArgs) -> ToolResult:
    workout = _get_workout(args.workout_id)
    keep(ctx, *_whole(workout), label=f"Removed {args.exercise} from: "
         f"{services.describe_workout(workout)}")  # fmt: skip
    if services.remove_exercise(workout, args.exercise):
        return ToolResult(
            True, f"Removed {args.exercise}; the workout was empty, so it was deleted."
        )
    return ToolResult(True, f"Removed {args.exercise}. Now: {_with_id(workout)}")


class ExerciseTracker(Tracker):
    slug = "exercise"
    name = "Gym"
    version = "0.36.0"
    menu_url = "exercise:workout_list"
    icon = "barbell"
    dashboard_inside = "activity"  # Gym sits inside the Activity card
    description = (
        "Workouts: strength sets (reps, weights, dumbbells, bodyweight) wherever they "
        "happen, home included, and anything done at the gym, gym cardio too (treadmill, "
        "exercise bike, rower, cross trainer)."
    )
    analyse_hint = (
        "one task per workout session, with all its exercises, not one per exercise. "
        "Anything the person says was at the gym goes here, whatever it is."
    )
    # Ben, 5 Dec: Gym never guesses a number. It asks, or leaves it blank.
    fallback_choice = LEAVE_BLANK
    fallback_rule = LEAVE_BLANK_RULE
    guidance = """Gym rules:
- Workouts are found by id: find_workouts shows each one as [id N].
- Sets are shown as "3 × 8 reps @ 60 kg" (three sets of 8 reps at 60 kg)."""
    change_guidance = """- Reuse a known exercise name when it is the same exercise ("bench" is \
"Bench Press (Barbell)" if that is known). Otherwise use a clear name.
- Weights are in kg. Convert pounds (1 lb = 0.4536 kg).
- Distances are in km. Convert miles (1 mile = 1.609 km); "5k" is 5 km.
- "3x8 at 60" means three sets of 8 reps at 60 kg: three items in sets.
- Strength sets are logged here wherever they happened (dumbbells at home too). A \
walk, run, ride or sport away from the gym is not logged here.
- Set at_home only when the person says they trained at home. Otherwise it was at the \
gym: never ask where.
- For gym cardio (treadmill, exercise bike, rower) use one set with the distance_km \
and duration_minutes the person gave. If either is missing, call ask_user first, e.g. \
"How far and how long was the treadmill run?". If they answer only one, log only that \
one and leave the other blank.
- For a strength exercise, ask for any missing sets, reps or weight (for a weighted \
lift) before logging it.
- For a gym session (strength exercises) with no length given, ask how long the \
whole session took, and put it in duration_minutes.
- Ask about all the missing numbers of a workout in one question, e.g. "How many \
sets and reps of bench, at what weight, and how long was the session?".
- For a question's choices, call find_workouts with that exercise and days 90 and \
offer up to 3 of the person's earlier results for it, written like "5 km in 27:00" or \
"3 × 8 reps @ 60 kg" (with the session length, e.g. "3 × 8 reps @ 60 kg, 50 min", \
when you also ask that). Never log numbers from an earlier workout unless the person \
picks them or says "same as last time".
- log_workout refuses when neither the message nor an answer has any number: ask \
first.
- To correct or delete a workout, call find_workouts first (with date when the person \
names a day), then delete_workout, update_workout, replace_sets or remove_exercise.
- Exercises recorded within a few hours on the same day join one session \
automatically. Set new_session only when the person says it was a separate workout."""

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="log_workout",
                description="Record a new workout with its exercises and sets.",
                args=LogWorkoutArgs,
                handler=_log_workout,
            ),
            Tool(
                name="delete_workout",
                description="Delete a whole workout and all its sets, by id.",
                args=WorkoutIdArgs,
                handler=_delete_workout,
            ),
            Tool(
                name="update_workout",
                description=(
                    "Change a workout's name, date, start time, duration, notes, or whether "
                    "it was at home or at the gym."
                ),
                args=UpdateWorkoutArgs,
                handler=_update_workout,
            ),
            Tool(
                name="replace_sets",
                description="Replace all sets of one exercise in a workout with corrected ones.",
                args=ReplaceSetsArgs,
                handler=_replace_sets,
            ),
            Tool(
                name="remove_exercise",
                description="Remove one exercise from a workout.",
                args=RemoveExerciseArgs,
                handler=_remove_exercise,
            ),
            Tool(
                name="find_workouts",
                description=(
                    "Find workouts on a day, in the last few days or with one exercise "
                    "(any part of its name). Shows each workout's id, date, length, "
                    "exercises and sets."
                ),
                args=FindWorkoutsArgs,
                handler=_find_workouts,
                kind="read",
            ),
        ]

    def context(self, ctx: ToolContext) -> str:
        names = services.known_exercises()
        lines = []
        if names:
            lines.append("Most used exercises: " + "; ".join(names))
        last = services.recent_workouts(ctx.today, days=30)
        if last:
            lines.append("Last workout: " + services.describe_workout(last[0]))
        return "\n".join(lines)

    def dashboard_widget(self, request, today: date) -> Widget:
        from trackers.exercise import page

        week = page.week_start(today)
        return Widget(
            template="exercise/_widget.html",
            url=reverse("exercise:workout_list"),
            period="This week",
            context={
                "heatmap": page.heatmap(today, week, page.categories()),
                "gym": page.gym_tracker(week),
                "since": page.days_since(today),
            },
        )

    def entry_records(self, entry) -> list[EntryRecord]:
        records = []
        for workout, exercises in services.entry_workouts(entry):
            added = "; ".join(
                f"{we.exercise.name}: {services.group_sets(we.sets.filter(source_entry=entry))}"
                for we in exercises
            )
            when = days.day_of(workout.started_at)
            records.append(
                EntryRecord(
                    f"{workout.name or 'Workout'}, {when:%a %-d %b}: {added}",
                    workout.get_absolute_url(),
                )
            )
        return records

    def undo_entry(self, entry) -> int:
        return services.undo_entry(entry)

    def claim_records(self, entry, job) -> None:
        services.claim_records(entry, job)

    def undo_job(self, job) -> int:
        return services.undo_job(job)

    def alert_types(self):
        from trackers.exercise.alerts import ALERT_TYPES

        return ALERT_TYPES

    def health_types(self):
        from agent.contract import HealthType
        from trackers.exercise import watch

        # Watch sessions that fit a Gym workout; Out and about takes the rest.
        return [HealthType("exercise", watch.save_health, watch.forget_health)]

    def tick(self, now) -> None:
        from trackers.exercise import watch

        watch.claim_recent(now)

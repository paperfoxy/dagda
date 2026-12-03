from __future__ import annotations

import re
from datetime import datetime, time

from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent.contract import Tool, ToolContext, ToolResult, Tracker
from agent.dates import resolve_date
from trackers.exercise import services
from trackers.exercise.models import Set, Workout


class SetArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reps: int | None = Field(default=None, ge=0, le=1000)
    weight_kg: float | None = Field(default=None, ge=0, le=1000)
    distance_km: float | None = Field(default=None, ge=0, le=500)
    duration_minutes: float | None = Field(default=None, ge=0, le=1440)
    rpe: float | None = Field(default=None, ge=1, le=10)
    warmup: bool = False


class ExerciseArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, description="Exercise name; reuse a known name if it matches.")
    sets: list[SetArgs] = Field(min_length=1, description="One item per set, in order.")


class LogWorkoutArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str = Field(default="today", description="today, yesterday, a weekday or YYYY-MM-DD")
    start_time: str | None = Field(default=None, description="HH:MM, 24-hour, if known")
    name: str = Field(default="", description="Short workout title, e.g. 'Push day' or 'Run'")
    duration_minutes: float | None = Field(default=None, ge=0, le=1440)
    exercises: list[ExerciseArgs] = Field(min_length=1)
    notes: str = ""
    new_session: bool = Field(
        default=False,
        description="Only true if the person says this is a separate workout from earlier today",
    )

    @field_validator("start_time")
    @classmethod
    def _check_time(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"\d{1,2}:\d{2}", value):
            raise ValueError("start_time must look like 07:30")
        return value


class RecentWorkoutsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int = Field(default=14, ge=1, le=90)
    exercise: str | None = Field(default=None, description="Only workouts with this exercise")
    date: str | None = Field(default=None, description="Only workouts on this day (overrides days)")


class WorkoutIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workout_id: int = Field(description="The id from recent_workouts")


class UpdateWorkoutArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workout_id: int = Field(description="The id from recent_workouts")
    name: str | None = None
    date: str | None = Field(default=None, description="New day: YYYY-MM-DD, a weekday, ...")
    start_time: str | None = Field(default=None, description="New start, HH:MM 24-hour")
    duration_minutes: float | None = Field(default=None, ge=0, le=1440)
    notes: str | None = None

    @field_validator("start_time")
    @classmethod
    def _check_time(cls, value: str | None) -> str | None:
        return LogWorkoutArgs._check_time(value)


class ReplaceSetsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workout_id: int = Field(description="The id from recent_workouts")
    exercise: ExerciseArgs = Field(description="The exercise with its full, corrected sets")


class RemoveExerciseArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workout_id: int = Field(description="The id from recent_workouts")
    exercise: str = Field(min_length=1)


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
        raise ValueError(f"No workout has id {workout_id}. Use recent_workouts to find it.")
    return workout


def _with_id(workout: Workout) -> str:
    return f"[id {workout.pk}] {services.describe_workout(workout)}"


def _log_workout(ctx: ToolContext, args: LogWorkoutArgs) -> ToolResult:
    day = resolve_date(args.date, ctx.today)
    start = _parse_time(args.start_time)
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
        now=ctx.now,
        new_session=args.new_session,
    )
    verb = "Logged" if created else "Added to the session:"
    return ToolResult(
        True, f"{verb} {services.describe_workout(workout)}", {"workout_id": workout.pk}
    )


def _recent_workouts(ctx: ToolContext, args: RecentWorkoutsArgs) -> ToolResult:
    on = resolve_date(args.date, ctx.today) if args.date else None
    workouts = services.recent_workouts(ctx.today, args.days, args.exercise, on=on)
    if not workouts:
        when = f"on {on:%a %d %b %Y}" if on else f"in the last {args.days} days"
        return ToolResult(True, f"No workouts {when}.")
    lines = [_with_id(w) for w in workouts]
    return ToolResult(True, f"{len(workouts)} workout(s).", {"workouts": lines})


def _delete_workout(ctx: ToolContext, args: WorkoutIdArgs) -> ToolResult:
    workout = _get_workout(args.workout_id)
    description = services.describe_workout(workout)
    workout.delete()
    return ToolResult(True, f"Deleted {description}", {"workout_id": args.workout_id})


def _update_workout(ctx: ToolContext, args: UpdateWorkoutArgs) -> ToolResult:
    workout = _get_workout(args.workout_id)
    local = timezone.localtime(workout.started_at)
    day = resolve_date(args.date, ctx.today) if args.date else local.date()
    start = _parse_time(args.start_time) or local.time()
    workout.started_at = datetime.combine(day, start, timezone.get_current_timezone())
    if args.name is not None:
        workout.name = args.name
    if args.notes is not None:
        workout.notes = args.notes
    if args.duration_minutes is not None:
        workout.duration_seconds = round(args.duration_minutes * 60) or None
    workout.save()
    return ToolResult(True, f"Updated {_with_id(workout)}", {"workout_id": workout.pk})


def _replace_sets(ctx: ToolContext, args: ReplaceSetsArgs) -> ToolResult:
    workout = _get_workout(args.workout_id)
    services.replace_sets(workout, args.exercise.name, _set_data(args.exercise))
    return ToolResult(True, f"Corrected {_with_id(workout)}", {"workout_id": workout.pk})


def _remove_exercise(ctx: ToolContext, args: RemoveExerciseArgs) -> ToolResult:
    workout = _get_workout(args.workout_id)
    if services.remove_exercise(workout, args.exercise):
        return ToolResult(
            True, f"Removed {args.exercise}; the workout was empty, so it was deleted."
        )
    return ToolResult(True, f"Removed {args.exercise}. Now: {_with_id(workout)}")


class ExerciseTracker(Tracker):
    slug = "exercise"
    name = "Exercise"
    description = (
        "Workouts: strength sets (reps, weight), runs, rides and other cardio. "
        "Logs new workouts and corrects or deletes past ones. "
        "Make one task per workout session, with all its exercises, not one per exercise."
    )
    guidance = """Exercise rules:
- Reuse a known exercise name when it is the same exercise ("bench" is "Bench Press (Barbell)" \
if that is known). Otherwise use a clear name.
- Weights are in kg. Convert pounds (1 lb = 0.4536 kg).
- "3x8 at 60" means three sets of 8 reps at 60 kg: three items in sets.
- For a run, ride or walk use one set with distance_km and duration_minutes.
- To delete or correct a workout, first call recent_workouts (with date when the person \
names a day) to get its id, then use delete_workout, update_workout, replace_sets or \
remove_exercise. Never call log_workout to change or delete something.
- Exercises logged within a few hours on the same day join one session automatically; \
only set new_session when the person says it was a separate workout."""

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="log_workout",
                description="Record a workout with its exercises and sets.",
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
                description="Change a workout's name, date, start time, duration or notes.",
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
                name="recent_workouts",
                description="List recent workouts, optionally for one exercise.",
                args=RecentWorkoutsArgs,
                handler=_recent_workouts,
                kind="read",
            ),
        ]

    def context(self, ctx: ToolContext) -> str:
        names = services.known_exercises()
        lines = []
        if names:
            lines.append("Known exercises: " + "; ".join(names))
        last = services.recent_workouts(ctx.today, days=30)
        if last:
            lines.append("Last workout: " + services.describe_workout(last[0]))
        return "\n".join(lines)

from __future__ import annotations

import re
from datetime import time

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent.contract import Tool, ToolContext, ToolResult, Tracker
from agent.dates import resolve_date
from trackers.exercise import services
from trackers.exercise.models import Set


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


def _log_workout(ctx: ToolContext, args: LogWorkoutArgs) -> ToolResult:
    day = resolve_date(args.date, ctx.today)
    start = None
    if args.start_time:
        hours, minutes = (int(p) for p in args.start_time.split(":"))
        if hours > 23 or minutes > 59:
            raise ValueError("start_time is not a real time of day.")
        start = time(hours, minutes)
    exercises = [
        (
            ex.name,
            [
                services.SetData(
                    reps=s.reps,
                    weight_kg=s.weight_kg,
                    distance_m=s.distance_km * 1000 if s.distance_km is not None else None,
                    duration_s=round(s.duration_minutes * 60)
                    if s.duration_minutes is not None
                    else None,
                    rpe=s.rpe,
                    kind=Set.Kind.WARMUP if s.warmup else Set.Kind.NORMAL,
                )
                for s in ex.sets
            ],
        )
        for ex in args.exercises
    ]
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
    workouts = services.recent_workouts(ctx.today, args.days, args.exercise)
    if not workouts:
        return ToolResult(True, f"No workouts in the last {args.days} days.")
    lines = [services.describe_workout(w) for w in workouts]
    return ToolResult(True, f"{len(workouts)} workout(s).", {"workouts": lines})


class ExerciseTracker(Tracker):
    slug = "exercise"
    name = "Exercise"
    description = "Workouts: strength sets (reps, weight), runs, rides and other cardio."
    guidance = """Exercise rules:
- Reuse a known exercise name when it is the same exercise ("bench" is "Bench Press (Barbell)" \
if that is known). Otherwise use a clear name.
- Weights are in kg. Convert pounds (1 lb = 0.4536 kg).
- "3x8 at 60" means three sets of 8 reps at 60 kg: three items in sets.
- For a run, ride or walk use one set with distance_km and duration_minutes.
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

"""Plain functions for reading and writing exercise data. Tools, views and the
importer all go through these."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from django.db.models import Count, Max
from django.utils import timezone

from trackers.exercise.models import (
    ExerciseType,
    Set,
    Source,
    Workout,
    WorkoutExercise,
    normalise_name,
)


def get_or_create_exercise(name: str) -> ExerciseType:
    name = " ".join(name.split())
    if not name:
        raise ValueError("Exercise name is empty.")
    exercise, _ = ExerciseType.objects.get_or_create(
        key=normalise_name(name), defaults={"name": name}
    )
    return exercise


@dataclass
class SetData:
    reps: int | None = None
    weight_kg: float | None = None
    distance_m: float | None = None
    duration_s: int | None = None
    rpe: float | None = None
    kind: str = Set.Kind.NORMAL
    notes: str = ""

    def is_empty(self) -> bool:
        return all(v is None for v in (self.reps, self.weight_kg, self.distance_m, self.duration_s))


def log_workout(
    *,
    day: date,
    exercises: list[tuple[str, list[SetData]]],
    name: str = "",
    start_time=None,
    duration_seconds: int | None = None,
    notes: str = "",
    source_entry=None,
    user=None,
) -> Workout:
    if not exercises:
        raise ValueError("A workout needs at least one exercise.")
    for exercise_name, sets in exercises:
        if not sets:
            raise ValueError(f"{exercise_name} has no sets.")
        for s in sets:
            if s.is_empty():
                raise ValueError(f"A set of {exercise_name} has no reps, weight, distance or time.")
    tz = timezone.get_current_timezone()
    started = datetime.combine(day, start_time or datetime.min.time().replace(hour=12), tz)
    workout = Workout.objects.create(
        name=name,
        started_at=started,
        duration_seconds=duration_seconds,
        notes=notes,
        source=Source.TYPED,
        source_entry=source_entry,
        user=user,
    )
    for position, (exercise_name, sets) in enumerate(exercises, start=1):
        we = WorkoutExercise.objects.create(
            workout=workout, exercise=get_or_create_exercise(exercise_name), order=position
        )
        Set.objects.bulk_create(
            Set(
                workout_exercise=we,
                order=i,
                kind=s.kind,
                reps=s.reps,
                weight_kg=s.weight_kg,
                distance_m=s.distance_m,
                duration_s=s.duration_s,
                rpe=s.rpe,
                notes=s.notes,
            )
            for i, s in enumerate(sets, start=1)
        )
    return workout


def known_exercises(limit: int = 40) -> list[str]:
    """Most-used exercise names first."""
    return list(
        ExerciseType.objects.annotate(n=Count("uses"))
        .order_by("-n", "name")
        .values_list("name", flat=True)[:limit]
    )


def describe_workout(workout: Workout) -> str:
    parts = []
    for we in workout.exercises.select_related("exercise").prefetch_related("sets"):
        sets = list(we.sets.all())
        parts.append(f"{we.exercise.name}: " + ", ".join(str(s) for s in sets))
    title = workout.name or "Workout"
    return f"{title} on {timezone.localtime(workout.started_at):%a %d %b}: " + "; ".join(parts)


def recent_workouts(today: date, days: int = 14, exercise: str | None = None) -> list[Workout]:
    tz = timezone.get_current_timezone()
    since = datetime.combine(today - timedelta(days=days - 1), datetime.min.time(), tz)
    qs = Workout.objects.filter(started_at__gte=since)
    if exercise:
        qs = qs.filter(exercises__exercise__key=normalise_name(exercise)).distinct()
    return list(qs.order_by("-started_at")[:20])


def best_weight(exercise: str) -> float | None:
    return Set.objects.filter(
        workout_exercise__exercise__key=normalise_name(exercise), weight_kg__isnull=False
    ).aggregate(best=Max("weight_kg"))["best"]

"""Plain functions for reading and writing exercise data. Tools, views and the
importer all go through these."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from django.db import transaction
from django.db.models import Count, Max
from django.utils import timezone

from dagda.days import at_on, bounds, day_of, day_start
from trackers.exercise.models import (
    ExerciseType,
    Set,
    Source,
    Workout,
    WorkoutExercise,
    normalise_name,
)


def matching_exercises(name: str):
    """Exercises whose name has every word of name, in any order: "bench" finds
    "Bench Press (Barbell)"."""
    found = ExerciseType.objects.all()
    for word in normalise_name(name).split():
        found = found.filter(key__contains=word)
    return found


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


SESSION_GAP = timedelta(hours=3)


def _session_time(day: date, start_time, now: datetime | None) -> datetime:
    tz = timezone.get_current_timezone()
    if start_time is not None:
        return at_on(day, start_time)
    if now is not None and day_of(now) == day:
        return timezone.localtime(now)
    return datetime.combine(day, datetime.min.time().replace(hour=12), tz)


def find_open_session(day: date, at: datetime, *, timed: bool, user=None, at_home: bool = False):
    """The typed workout that new exercises on `day` should join, if any. A session at
    home and one at the gym never join each other.

    With a known time, that is a session on the same day that started at most
    SESSION_GAP before it (or after it, when logging something done earlier).
    Without one (an earlier day, no time given), the latest typed session that day.
    """
    day_start, day_end = bounds(day)
    candidates = Workout.objects.filter(
        source=Source.TYPED, started_at__gte=day_start, started_at__lt=day_end, at_home=at_home
    )
    if user is not None:
        candidates = candidates.filter(user=user)
    if timed:
        candidates = candidates.filter(
            started_at__gte=at - SESSION_GAP, started_at__lte=at + SESSION_GAP
        )
    return candidates.order_by("-started_at").first()


def _add_sets(
    workout: Workout, exercises: list[tuple[str, list[SetData]]], source_entry=None
) -> None:
    next_order = (workout.exercises.aggregate(m=Max("order"))["m"] or 0) + 1
    for exercise_name, sets in exercises:
        exercise = get_or_create_exercise(exercise_name)
        we = workout.exercises.filter(exercise=exercise).first()
        if we is None:
            we = WorkoutExercise.objects.create(
                workout=workout, exercise=exercise, order=next_order
            )
            next_order += 1
        first = (we.sets.aggregate(m=Max("order"))["m"] or 0) + 1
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
                source_entry=source_entry,
            )
            for i, s in enumerate(sets, start=first)
        )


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
    now: datetime | None = None,
    new_session: bool = False,
    at_home: bool = False,
) -> tuple[Workout, bool]:
    """Record exercises, joining today's open session unless `new_session`.

    Returns the workout and whether it was newly created.
    """
    if not exercises:
        raise ValueError("A workout needs at least one exercise.")
    for exercise_name, sets in exercises:
        if not sets:
            raise ValueError(f"{exercise_name} has no sets.")
        for s in sets:
            if s.is_empty():
                raise ValueError(f"A set of {exercise_name} has no reps, weight, distance or time.")
    at = _session_time(day, start_time, now)
    workout = None
    if not new_session:
        timed = start_time is not None or (now is not None and day_of(now) == day)
        workout = find_open_session(day, at, timed=timed, user=user, at_home=at_home)
    created = workout is None
    if created:
        workout = Workout.objects.create(
            name=name,
            started_at=at,
            duration_seconds=duration_seconds,
            notes=notes,
            at_home=at_home,
            source=Source.TYPED,
            source_entry=source_entry,
            user=user,
        )
    else:
        changed = []
        if name and not workout.name:
            workout.name = name
            changed.append("name")
        if notes:
            workout.notes = f"{workout.notes}\n{notes}".strip()
            changed.append("notes")
        if start_time is not None and at < workout.started_at:
            workout.started_at = at
            changed.append("started_at")
        if duration_seconds:
            workout.duration_seconds = duration_seconds
            changed.append("duration_seconds")
        if changed:
            workout.save(update_fields=changed)
    _add_sets(workout, exercises, source_entry)
    return workout, created


def merge_workouts(workouts: list[Workout]) -> Workout:
    """Fold several workouts into the earliest one, keeping every set."""
    workouts = sorted(workouts, key=lambda w: w.started_at)
    if len(workouts) < 2:
        raise ValueError("Pick at least two workouts to merge.")
    target, rest = workouts[0], workouts[1:]
    for other in rest:
        for we in other.exercises.select_related("exercise").prefetch_related("sets"):
            data = [
                SetData(
                    reps=s.reps,
                    weight_kg=s.weight_kg,
                    distance_m=s.distance_m,
                    duration_s=s.duration_s,
                    rpe=s.rpe,
                    kind=s.kind,
                    notes=s.notes,
                )
                for s in we.sets.all()
            ]
            if data:
                _add_sets(target, [(we.exercise.name, data)])
        if other.notes:
            target.notes = f"{target.notes}\n{other.notes}".strip()
        if not target.name and other.name:
            target.name = other.name
        other.watch_sessions.update(workout=target)
        other.delete()
    target.save()
    return target


def known_exercises(limit: int = 40) -> list[str]:
    """Most-used exercise names first."""
    return list(
        ExerciseType.objects.annotate(n=Count("uses"))
        .order_by("-n", "name")
        .values_list("name", flat=True)[:limit]
    )


def set_label(s: Set) -> str:
    """One set for the model, e.g. "8 reps @ 60 kg" or "5 km in 27:00"."""
    parts = []
    if s.reps is not None:
        parts.append(f"{s.reps} reps")
    if s.weight_kg is not None:
        parts.append(f"@ {s.weight_kg:g} kg" if parts else f"{s.weight_kg:g} kg")
    if s.distance_m is not None:
        parts.append(f"{s.distance_m / 1000:g} km")
    if s.duration_s is not None:
        minutes, seconds = divmod(s.duration_s, 60)
        parts.append(f"in {minutes}:{seconds:02d}" if parts else f"{minutes}:{seconds:02d}")
    label = " ".join(parts) or "empty set"
    if s.kind == Set.Kind.WARMUP:
        label += " (warm-up)"
    return label


def group_sets(sets) -> str:
    """Runs of identical sets collapse: "3 × 8 reps @ 60 kg, 1 × 6 reps @ 65 kg"."""
    groups: list[list] = []
    for label in (set_label(s) for s in sets):
        if groups and groups[-1][0] == label:
            groups[-1][1] += 1
        else:
            groups.append([label, 1])
    return ", ".join(f"{count} × {label}" for label, count in groups)


def describe_workout(workout: Workout) -> str:
    parts = [
        f"{we.exercise.name}: {group_sets(we.sets.all())}"
        for we in workout.exercises.select_related("exercise").prefetch_related("sets")
    ]
    title = workout.name or "Workout"
    length = f", {round(workout.duration_seconds / 60)} min" if workout.duration_seconds else ""
    where = " at home" if workout.at_home else ""
    return f"{title}{where} on {day_of(workout.started_at):%a %d %b}{length}: " + "; ".join(parts)


def recent_workouts(
    today: date, days: int = 14, exercise: str | None = None, on: date | None = None
) -> list[Workout]:
    if on is not None:
        start, end = bounds(on)
        qs = Workout.objects.filter(started_at__gte=start, started_at__lt=end)
    else:
        qs = Workout.objects.filter(started_at__gte=day_start(today - timedelta(days=days - 1)))
    if exercise:
        qs = qs.filter(exercises__exercise__in=matching_exercises(exercise)).distinct()
    return list(qs.order_by("-started_at")[:20])


def replace_sets(
    workout: Workout, exercise_name: str, sets: list[SetData], source_entry=None
) -> WorkoutExercise:
    """Swap an exercise's sets in a workout for new ones (adding the exercise if missing).

    Corrected sets keep the entry that first added them, so undoing that entry still
    removes them; `source_entry` is only used for an exercise that wasn't there."""
    for s in sets:
        if s.is_empty():
            raise ValueError(f"A set of {exercise_name} has no reps, weight, distance or time.")
    exercise = get_or_create_exercise(exercise_name)
    we = workout.exercises.filter(exercise=exercise).first()
    if we is not None:
        first = we.sets.first()
        source_entry = first.source_entry if first else None
        we.sets.all().delete()
    _add_sets(workout, [(exercise.name, sets)], source_entry)
    return workout.exercises.get(exercise=exercise)


def remove_exercise(workout: Workout, exercise_name: str) -> bool:
    """Remove one exercise from a workout. Returns True if the workout became empty
    and was deleted."""
    key = normalise_name(exercise_name)
    we = workout.exercises.filter(exercise__key=key).first()
    if we is None:
        names = ", ".join(workout.exercises.values_list("exercise__name", flat=True))
        raise ValueError(f"{exercise_name} is not in that workout. It has: {names}.")
    we.delete()
    if not workout.exercises.exists():
        workout.delete()
        return True
    return False


def entry_workouts(entry) -> list[tuple[Workout, list[WorkoutExercise]]]:
    """The workouts an entry added sets to, with the exercises it added to."""
    found: dict[int, tuple[Workout, list[WorkoutExercise]]] = {}
    sets = Set.objects.filter(source_entry=entry).select_related(
        "workout_exercise__workout", "workout_exercise__exercise"
    )
    for s in sets:
        we = s.workout_exercise
        workout, exercises = found.setdefault(we.workout_id, (we.workout, []))
        if we not in exercises:
            exercises.append(we)
    return list(found.values())


def undo_entry(entry) -> int:
    """Remove every set the entry added, then any exercise or workout left empty.
    Returns how many sets were removed."""
    return _remove_sets(Set.objects.filter(source_entry=entry))


def undo_job(job) -> int:
    """Remove the sets one task added (a stopped task), then anything left empty."""
    return _remove_sets(Set.objects.filter(source_job=job))


def claim_records(entry, job) -> None:
    Set.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)


@transaction.atomic
def _remove_sets(sets) -> int:
    touched = set(sets.values_list("workout_exercise_id", flat=True))
    workouts = set(
        WorkoutExercise.objects.filter(id__in=touched).values_list("workout_id", flat=True)
    )
    removed, _ = sets.delete()
    WorkoutExercise.objects.filter(id__in=touched, sets__isnull=True).delete()
    Workout.objects.filter(id__in=workouts, exercises__isnull=True).delete()
    return removed

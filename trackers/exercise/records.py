"""Personal records: the best sets and sessions for each exercise.

Warm-up sets never count. Estimated one-rep max uses the Epley formula,
weight × (1 + reps / 30), and only for sets of 1 to 15 reps (Ben's usual top rep count), where it is
reasonably close.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from trackers.exercise.models import ExerciseType, Set, Workout

E1RM_MAX_REPS = 15  # Ben trains up to 15 reps; Epley drifts more past that
PACE_MIN_M = 1000  # pace records only for efforts of at least 1 km


def e1rm(weight_kg: float | None, reps: int | None) -> float | None:
    if not weight_kg or not reps or reps > E1RM_MAX_REPS:
        return None
    return weight_kg if reps == 1 else weight_kg * (1 + reps / 30)


def _clock(seconds: float) -> str:
    seconds = round(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


@dataclass
class Record:
    label: str  # "Heaviest"
    value: str  # "100 kg × 3"
    workout: Workout

    @property
    def at(self) -> datetime:
        return self.workout.started_at


@dataclass
class Session:
    """One workout's sets of the exercise, for the exercise page."""

    workout: Workout
    sets: list[Set]
    best: Set | None = None
    e1rm: float | None = None
    volume: float = 0.0
    records: list[str] = field(default_factory=list)  # records first set in this session


# Each record: label, a score for a set (higher is better, None to skip), and its text.
SET_RECORDS = [
    ("Heaviest", lambda s: (s.weight_kg, s.reps or 0) if s.weight_kg else None,
     lambda s: s.summary()),
    ("Best estimated 1RM", lambda s: e1rm(s.weight_kg, s.reps),
     lambda s: f"{e1rm(s.weight_kg, s.reps):.1f} kg ({s.summary()})"),
    ("Most reps", lambda s: s.reps if s.reps and not s.weight_kg else None,
     lambda s: f"{s.reps} reps"),
    ("Longest distance", lambda s: s.distance_m or None, lambda s: s.summary()),
    ("Longest time", lambda s: s.duration_s if s.duration_s and not s.distance_m else None,
     lambda s: _clock(s.duration_s)),
    ("Fastest pace",
     lambda s: -s.duration_s / s.distance_m
     if s.duration_s and s.distance_m and s.distance_m >= PACE_MIN_M else None,
     lambda s: f"{_clock(s.duration_s * 1000 / s.distance_m)} per km ({s.summary()})"),
]  # fmt: skip


def history(exercise: ExerciseType) -> list[Session]:
    """Every session of the exercise, oldest first, with the records each one set."""
    sets = (
        Set.objects.filter(workout_exercise__exercise=exercise)
        .exclude(kind=Set.Kind.WARMUP)
        .select_related("workout_exercise__workout")
        .order_by("workout_exercise__workout__started_at", "workout_exercise__order", "order")
    )
    sessions: dict[int, Session] = {}
    for s in sets:
        workout = s.workout_exercise.workout
        sessions.setdefault(workout.pk, Session(workout, [])).sets.append(s)
    best_so_far: dict[str, object] = {}
    volume_best = 0.0
    for session in sessions.values():
        session.best = max(
            session.sets,
            key=lambda s: (s.weight_kg or 0, s.distance_m or 0, s.duration_s or 0, s.reps or 0),
        )
        session.e1rm = max((e1rm(s.weight_kg, s.reps) or 0 for s in session.sets), default=0)
        session.e1rm = session.e1rm or None
        session.volume = sum((s.weight_kg or 0) * (s.reps or 0) for s in session.sets)
        for label, score, _ in SET_RECORDS:
            top = max((v for v in (score(s) for s in session.sets) if v is not None), default=None)
            if top is not None and (label not in best_so_far or top > best_so_far[label]):
                if label in best_so_far:  # the first session is a baseline, not a record
                    session.records.append(label)
                best_so_far[label] = top
        if session.volume > volume_best:
            if volume_best:
                session.records.append("Most volume")
            volume_best = session.volume
    return list(sessions.values())


def personal_records(exercise: ExerciseType, sessions: list[Session] | None = None) -> list[Record]:
    """The exercise's current records. The earliest session to reach a record holds it."""
    sessions = history(exercise) if sessions is None else sessions
    records: list[Record] = []
    for label, score, text in SET_RECORDS:
        best = None
        for session in sessions:
            for s in session.sets:
                value = score(s)
                if value is not None and (best is None or value > best[0]):
                    best = (value, s, session.workout)
        if best is not None:
            records.append(Record(label, text(best[1]), best[2]))
    top = max(sessions, key=lambda x: x.volume, default=None)
    if top is not None and top.volume:
        records.append(Record("Most volume", f"{top.volume:,.0f} kg", top.workout))
    return records

"""Import workouts from a Strong app CSV export.

Safe to run again with a newer export: every set gets a stable key from its
workout's date and name, the exercise and its position, so rows Dagda already
has are left alone (or updated if you edited them in Strong) and only new rows
are added. Sets deleted in Strong are not deleted here.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from trackers.exercise.models import Set, Source, Workout, WorkoutExercise
from trackers.exercise.services import get_or_create_exercise

LB_TO_KG = 0.45359237
DISTANCE_TO_M = {"km": 1000.0, "mi": 1609.344, "m": 1.0}
SET_KINDS = {"w": Set.Kind.WARMUP, "d": Set.Kind.DROP, "f": Set.Kind.FAILURE}
REQUIRED = {"Date", "Workout Name", "Exercise Name", "Set Order"}


@dataclass
class ImportReport:
    workouts_new: int = 0
    sets_new: int = 0
    sets_changed: int = 0
    sets_unchanged: int = 0
    rows_skipped: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        return (
            f"{self.sets_new} new sets ({self.workouts_new} new workouts), "
            f"{self.sets_changed} changed, {self.sets_unchanged} already here, "
            f"{self.rows_skipped} rows skipped"
        )


@dataclass
class _ParsedSet:
    key: str
    kind: str
    reps: int | None
    weight_kg: float | None
    distance_m: float | None
    duration_s: int | None
    rpe: float | None
    notes: str

    def fields(self) -> dict:
        return {
            "kind": self.kind,
            "reps": self.reps,
            "weight_kg": self.weight_kg,
            "distance_m": self.distance_m,
            "duration_s": self.duration_s,
            "rpe": self.rpe,
            "notes": self.notes,
        }


@dataclass
class _ParsedWorkout:
    key: str
    name: str
    started_at: datetime
    duration_s: int | None
    notes: str
    exercises: dict[str, list[_ParsedSet]] = field(default_factory=dict)


def parse_duration(text: str) -> int | None:
    text = (text or "").strip().lower()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    total, matched = 0, False
    for amount, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", text):
        matched = True
        total += float(amount) * {"h": 3600, "m": 60, "s": 1}[unit]
    return round(total) if matched else None


def _number(text: str | None) -> float | None:
    text = (text or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value


def _reader(text: str) -> csv.DictReader:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return csv.DictReader(io.StringIO(text), dialect=dialect)


def parse(text: str, *, weight_unit: str = "kg", distance_unit: str = "km", report: ImportReport):
    text = text.lstrip("﻿")
    reader = _reader(text)
    columns = set(reader.fieldnames or [])
    missing = REQUIRED - columns
    if missing:
        raise ValueError(
            "This doesn't look like a Strong export. Missing columns: " + ", ".join(sorted(missing))
        )
    tz = timezone.get_current_timezone()
    workouts: dict[str, _ParsedWorkout] = {}
    for line_no, row in enumerate(reader, start=2):
        raw_date = (row.get("Date") or "").strip()
        workout_name = (row.get("Workout Name") or "").strip()
        exercise_name = (row.get("Exercise Name") or "").strip()
        order_text = (row.get("Set Order") or "").strip().lower()
        try:
            started = datetime.strptime(raw_date, "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz)
        except ValueError:
            report.rows_skipped += 1
            report.problems.append(f"Line {line_no}: unreadable date {raw_date!r}.")
            continue
        if not exercise_name:
            report.rows_skipped += 1
            continue
        if order_text.isdigit():
            kind = Set.Kind.NORMAL
        elif order_text in SET_KINDS:
            kind = SET_KINDS[order_text]
        else:  # e.g. rest-timer rows
            report.rows_skipped += 1
            continue

        unit = (row.get("Weight Unit") or weight_unit).strip().lower()
        weight = _number(row.get("Weight"))
        if weight is not None and unit in {"lb", "lbs"}:
            weight = round(weight * LB_TO_KG, 2)
        d_unit = (row.get("Distance Unit") or distance_unit).strip().lower()
        distance = _number(row.get("Distance"))
        if distance is not None:
            distance = distance * DISTANCE_TO_M.get(d_unit, 1000.0)
        reps = _number(row.get("Reps"))
        seconds = _number(row.get("Seconds"))
        rpe = _number(row.get("RPE"))
        parsed_set_values = (weight, reps, distance, seconds)
        if all(v in (None, 0) for v in parsed_set_values):
            report.rows_skipped += 1
            continue

        workout_key = f"strong:{raw_date}|{workout_name}"
        workout = workouts.get(workout_key)
        if workout is None:
            workout = workouts[workout_key] = _ParsedWorkout(
                key=workout_key,
                name=workout_name,
                started_at=started,
                duration_s=parse_duration(row.get("Duration") or ""),
                notes=(row.get("Workout Notes") or "").strip(),
            )
        sets = workout.exercises.setdefault(exercise_name, [])
        position = len(sets) + 1
        sets.append(
            _ParsedSet(
                key=f"{workout_key}|{exercise_name}|{position}",
                kind=kind,
                reps=int(reps) if reps else None,
                weight_kg=weight if weight else None,
                distance_m=distance if distance else None,
                duration_s=int(seconds) if seconds else None,
                rpe=rpe,
                notes=(row.get("Notes") or "").strip(),
            )
        )
    return list(workouts.values())


def import_strong(
    text: str, *, weight_unit: str = "kg", distance_unit: str = "km", dry_run: bool = False
) -> ImportReport:
    report = ImportReport()
    parsed = parse(text, weight_unit=weight_unit, distance_unit=distance_unit, report=report)
    with transaction.atomic():
        for pw in parsed:
            workout = Workout.objects.filter(external_key=pw.key).first()
            if workout is None:
                workout = Workout.objects.create(
                    name=pw.name,
                    started_at=pw.started_at,
                    duration_seconds=pw.duration_s,
                    notes=pw.notes,
                    source=Source.STRONG,
                    external_key=pw.key,
                )
                report.workouts_new += 1
            for order, (exercise_name, sets) in enumerate(pw.exercises.items(), start=1):
                exercise = get_or_create_exercise(exercise_name)
                we = WorkoutExercise.objects.filter(workout=workout, exercise=exercise).first()
                if we is None:
                    we = WorkoutExercise.objects.create(
                        workout=workout, exercise=exercise, order=order
                    )
                for position, ps in enumerate(sets, start=1):
                    existing = Set.objects.filter(external_key=ps.key).first()
                    if existing is None:
                        Set.objects.create(
                            workout_exercise=we, order=position, external_key=ps.key, **ps.fields()
                        )
                        report.sets_new += 1
                        continue
                    changed = {
                        name: value
                        for name, value in ps.fields().items()
                        if getattr(existing, name) != value
                    }
                    if changed:
                        for name, value in changed.items():
                            setattr(existing, name, value)
                        existing.save()
                        report.sets_changed += 1
                    else:
                        report.sets_unchanged += 1
        if dry_run:
            transaction.set_rollback(True)
    return report

"""Import workouts from a Strong app CSV export.

Reads both layouts Strong has used: the current one (Workout, Exercise, Set,
"Weight (kg)", "Distance (m)", "Duration (s)", Timezone, Exercise Notes) and the
older one (Workout Name, Exercise Name, Set Order, Weight, Distance, Seconds).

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
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction
from django.utils import timezone

from trackers.exercise.models import Set, Source, Workout, WorkoutExercise
from trackers.exercise.services import get_or_create_exercise

LB_TO_KG = 0.45359237
WEIGHT_TO_KG = {"kg": 1.0, "kgs": 1.0, "lb": LB_TO_KG, "lbs": LB_TO_KG}
DISTANCE_TO_M = {"km": 1000.0, "mi": 1609.344, "miles": 1609.344, "m": 1.0, "ft": 0.3048}
SET_KINDS = {
    "w": Set.Kind.WARMUP,
    "warmup": Set.Kind.WARMUP,
    "warm up": Set.Kind.WARMUP,
    "warm-up": Set.Kind.WARMUP,
    "d": Set.Kind.DROP,
    "drop": Set.Kind.DROP,
    "drop set": Set.Kind.DROP,
    "f": Set.Kind.FAILURE,
    "failure": Set.Kind.FAILURE,
}
# Strong has exported two layouts. Each role lists the column names it has had,
# newest first; weight and distance can also carry their unit in the header,
# such as "Weight (kg)" or "Distance (m)".
COLUMNS = {
    "date": ["Date"],
    "timezone": ["Timezone"],
    "workout": ["Workout", "Workout Name"],
    "workout_duration": ["Workout Duration (s)", "Duration"],
    "exercise": ["Exercise", "Exercise Name"],
    "set": ["Set", "Set Order"],
    "reps": ["Reps"],
    "rpe": ["RPE"],
    "seconds": ["Duration (s)", "Seconds"],
    "set_notes": ["Notes"],
    "exercise_notes": ["Exercise Notes"],
    "workout_notes": ["Workout Notes"],
    "weight_unit": ["Weight Unit"],
    "distance_unit": ["Distance Unit"],
}
REQUIRED = ("date", "workout", "exercise", "set")
UNIT_HEADER = re.compile(r"^\s*(Weight|Distance)\s*\(\s*([A-Za-z]+)\s*\)\s*$")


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
    exercise_notes: dict[str, str] = field(default_factory=dict)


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


def _columns(fieldnames: list[str]) -> dict[str, str]:
    """Map each role to the column this file uses for it."""
    present = {name.strip(): name for name in fieldnames}
    found = {}
    for role, names in COLUMNS.items():
        for name in names:
            if name in present:
                found[role] = present[name]
                break
    for stripped, original in present.items():
        match = UNIT_HEADER.match(stripped)
        if match:
            role = match.group(1).lower()
            found[role] = original
            found[f"{role}_header_unit"] = match.group(2).lower()
    for role in ("weight", "distance"):
        if role not in found and role.title() in present:
            found[role] = present[role.title()]
    return found


def _zone(text: str, fallback):
    """Read Strong's "Europe/London (+00:00)" timezone cell."""
    text = (text or "").strip()
    if not text:
        return fallback
    name = text.split("(")[0].strip()
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    match = re.search(r"([+-])(\d{1,2}):?(\d{2})", text)
    if match:
        sign = -1 if match.group(1) == "-" else 1
        offset = timedelta(hours=int(match.group(2)), minutes=int(match.group(3)))
        return dt_timezone(sign * offset)
    return fallback


def _parse_date(text: str) -> datetime | None:
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def parse(text: str, *, weight_unit: str = "kg", distance_unit: str = "km", report: ImportReport):
    """Read either Strong layout.

    weight_unit and distance_unit are only used when the file doesn't say: the
    current export names the unit in its headers ("Weight (kg)", "Distance (m)").
    """
    text = text.lstrip("\ufeff")
    reader = _reader(text)
    cols = _columns(list(reader.fieldnames or []))
    missing = [COLUMNS[role][0] for role in REQUIRED if role not in cols]
    if missing:
        raise ValueError(
            "This doesn't look like a Strong export. Missing columns: " + ", ".join(missing)
        )

    def cell(row, role):
        column = cols.get(role)
        return (row.get(column) or "").strip() if column else ""

    local_tz = timezone.get_current_timezone()
    weight_default = cols.get("weight_header_unit", weight_unit)
    distance_default = cols.get("distance_header_unit", distance_unit)
    workouts: dict[str, _ParsedWorkout] = {}
    for line_no, row in enumerate(reader, start=2):
        if not any((value or "").strip() for value in row.values() if isinstance(value, str)):
            continue
        raw_date = cell(row, "date")
        workout_name = cell(row, "workout")
        exercise_name = cell(row, "exercise")
        order_text = cell(row, "set").lower()
        naive = _parse_date(raw_date)
        if naive is None:
            report.rows_skipped += 1
            report.problems.append(f"Line {line_no}: unreadable date {raw_date!r}.")
            continue
        started = naive.replace(tzinfo=_zone(cell(row, "timezone"), local_tz))
        if not exercise_name:
            report.rows_skipped += 1
            continue
        if order_text.isdigit():
            kind = Set.Kind.NORMAL
        elif order_text in SET_KINDS:
            kind = SET_KINDS[order_text]
        else:  # e.g. old "Rest Timer" rows
            report.rows_skipped += 1
            continue

        w_unit = (cell(row, "weight_unit") or weight_default).lower()
        weight = _number(cell(row, "weight"))
        if weight is not None:
            weight = round(weight * WEIGHT_TO_KG.get(w_unit, 1.0), 2)
        d_unit = (cell(row, "distance_unit") or distance_default).lower()
        distance = _number(cell(row, "distance"))
        if distance is not None:
            distance = round(distance * DISTANCE_TO_M.get(d_unit, 1000.0), 2)
        reps = _number(cell(row, "reps"))
        seconds = _number(cell(row, "seconds"))
        rpe = _number(cell(row, "rpe"))
        if all(v in (None, 0) for v in (weight, reps, distance, seconds)):
            report.rows_skipped += 1
            continue

        # Same key scheme as before, so workouts imported from the old layout
        # are recognised when the new layout is uploaded.
        workout_key = f"strong:{raw_date}|{workout_name}"
        workout = workouts.get(workout_key)
        if workout is None:
            workout = workouts[workout_key] = _ParsedWorkout(
                key=workout_key,
                name=workout_name,
                started_at=started,
                duration_s=parse_duration(cell(row, "workout_duration")),
                notes=cell(row, "workout_notes"),
            )
        sets = workout.exercises.setdefault(exercise_name, [])
        exercise_notes = cell(row, "exercise_notes")
        if exercise_notes:
            workout.exercise_notes.setdefault(exercise_name, exercise_notes)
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
                notes=cell(row, "set_notes"),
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
                    # a Strong routine named "Home ..." was at home (Ben, 8 Dec)
                    at_home="home" in pw.name.casefold(),
                    source=Source.STRONG,
                    external_key=pw.key,
                )
                report.workouts_new += 1
            for order, (exercise_name, sets) in enumerate(pw.exercises.items(), start=1):
                exercise = get_or_create_exercise(exercise_name)
                notes = pw.exercise_notes.get(exercise_name, "")
                we = WorkoutExercise.objects.filter(workout=workout, exercise=exercise).first()
                if we is None:
                    we = WorkoutExercise.objects.create(
                        workout=workout, exercise=exercise, order=order, notes=notes
                    )
                elif notes and not we.notes:
                    we.notes = notes
                    we.save(update_fields=["notes"])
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

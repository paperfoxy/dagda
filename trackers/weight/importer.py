"""Import weigh-ins from a CSV, such as the gym's FitQuest scale history.

One row per weigh-in. Columns (header names, any order; only date and weight_kg needed):

    date, time, weight_kg, fat_kg, fat_pct, muscle_kg, water_kg, water_pct,
    water_intra_pct, water_extra_pct, metabolic_age, metabolic_rate_kcal

FitQuest's history charts give body water in kg, so water_kg is turned into a % of the
weight. A row with no time is filed at 12:00 (the app's history only gives dates).

Rows are keyed "import:<date> <time>", so uploading the same file again only changes what
changed. Synced and typed data take precedence: a row is skipped when the same Dagda day
already has a weigh-in that didn't come from an import.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from django.db import transaction
from django.utils import timezone

from dagda.days import day_of, day_start
from trackers.weight.models import WeighIn

DEFAULT_TIME = time(12, 0)
NUMBERS = {
    # column: (lowest, highest)
    "weight_kg": (20, 400),
    "fat_kg": (0, 400),
    "fat_pct": (0, 90),
    "muscle_kg": (0, 200),
    "water_kg": (0, 300),
    "water_pct": (0, 100),
    "water_intra_pct": (0, 100),
    "water_extra_pct": (0, 100),
    "metabolic_age": (0, 120),
    "metabolic_rate_kcal": (0, 10000),
}
FIELDS = (
    "weight_kg",
    "fat_kg",
    "muscle_kg",
    "water_pct",
    "water_intra_pct",
    "water_extra_pct",
    "metabolic_age",
    "metabolic_rate_kcal",
)


@dataclass
class Row:
    line: int
    measured_at: datetime
    values: dict

    @property
    def key(self) -> str:
        return f"import:{timezone.localtime(self.measured_at):%Y-%m-%d %H:%M}"


@dataclass
class ImportReport:
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    skipped: int = 0
    rows: list[Row] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        return (
            f"{self.new} new weigh-ins, {self.changed} changed, "
            f"{self.unchanged} already here, {self.skipped} rows skipped"
        )


def _number(raw: str, column: str):
    value = float(raw.replace(",", "."))
    low, high = NUMBERS[column]
    if not low <= value <= high:
        raise ValueError(f"{column} {raw} is outside {low} to {high}")
    if column in ("metabolic_age", "metabolic_rate_kcal"):
        return round(value)
    return round(value, 2)


def _parse_date(raw: str) -> date:
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d %b %y", "%d %b %Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unreadable date {raw!r}")


def _parse_time(raw: str) -> time:
    if not raw.strip():
        return DEFAULT_TIME
    return datetime.strptime(raw.strip(), "%H:%M").time()


def parse(text: str) -> tuple[list[Row], list[str]]:
    reader = csv.DictReader(io.StringIO(text))
    headers = {(h or "").strip().lower() for h in reader.fieldnames or []}
    if not {"date", "weight_kg"} <= headers:
        raise ValueError("The file needs at least a date and a weight_kg column.")
    rows, problems = [], []
    for line, raw in enumerate(reader, start=2):
        cells = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        if not any(cells.values()):
            continue
        try:
            day = _parse_date(cells.get("date", ""))
            at = timezone.make_aware(datetime.combine(day, _parse_time(cells.get("time", ""))))
            values = {col: _number(cells[col], col) for col in NUMBERS if cells.get(col, "") != ""}
        except ValueError as exc:
            problems.append(f"Line {line}: {exc}.")
            continue
        if "weight_kg" not in values:
            problems.append(f"Line {line}: no weight.")
            continue
        weight = values["weight_kg"]
        if "fat_pct" in values:
            fat_pct = values.pop("fat_pct")
            values.setdefault("fat_kg", round(weight * fat_pct / 100, 2))
        if "water_kg" in values:
            water_kg = values.pop("water_kg")
            values.setdefault("water_pct", round(water_kg / weight * 100, 1))
        rows.append(Row(line, at, values))
    return rows, problems


def import_weigh_ins(text: str, *, user=None, dry_run: bool = False) -> ImportReport:
    rows, problems = parse(text)
    report = ImportReport(rows=rows, problems=problems)
    report.skipped = len(problems)
    with transaction.atomic():
        for row in rows:
            day = day_of(row.measured_at)
            others = _others_on(day)
            if others:
                report.skipped += 1
                report.problems.append(
                    f"Line {row.line}: {day:%d %b %Y} already has a "
                    f"{others[0].get_source_display().lower()} weigh-in, which wins."
                )
                continue
            existing = WeighIn.objects.filter(external_key=row.key).first()
            fields = {name: row.values.get(name) for name in FIELDS}
            if existing is None:
                report.new += 1
                if not dry_run:
                    WeighIn.objects.create(
                        user=user,
                        measured_at=row.measured_at,
                        source=WeighIn.Source.IMPORT,
                        external_key=row.key,
                        **fields,
                    )
            elif any(getattr(existing, k) != v for k, v in fields.items()):
                report.changed += 1
                if not dry_run:
                    for k, v in fields.items():
                        setattr(existing, k, v)
                    existing.save()
            else:
                report.unchanged += 1
    return report


def _others_on(day: date) -> list[WeighIn]:
    """Weigh-ins on this Dagda day that didn't come from an import."""
    return list(
        WeighIn.objects.exclude(source=WeighIn.Source.IMPORT).filter(
            measured_at__gte=day_start(day), measured_at__lt=day_start(day + timedelta(days=1))
        )
    )

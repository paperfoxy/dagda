from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from trackers.exercise.strong import import_strong


class Command(BaseCommand):
    help = "Import (or top up from) a Strong app CSV export. Safe to run repeatedly."

    def add_arguments(self, parser):
        parser.add_argument("csv_path")
        parser.add_argument("--dry-run", action="store_true", help="Report only; change nothing.")
        parser.add_argument("--weight-unit", choices=["kg", "lb"], default="kg")
        parser.add_argument("--distance-unit", choices=["km", "mi", "m"], default="km")

    def handle(self, csv_path, dry_run, weight_unit, distance_unit, **options):
        path = Path(csv_path)
        if not path.exists():
            raise CommandError(f"{path} does not exist.")
        try:
            report = import_strong(
                path.read_text(encoding="utf-8-sig"),
                weight_unit=weight_unit,
                distance_unit=distance_unit,
                dry_run=dry_run,
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        prefix = "Dry run: would import " if dry_run else "Imported "
        self.stdout.write(prefix + report.summary + ".")
        for problem in report.problems[:20]:
            self.stdout.write(f"  {problem}")

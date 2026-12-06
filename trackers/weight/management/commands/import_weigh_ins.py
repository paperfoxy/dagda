from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from trackers.weight.importer import import_weigh_ins


class Command(BaseCommand):
    help = (
        "Import weigh-ins from a CSV (date, time, weight_kg, fat_kg, muscle_kg, water_kg, ...). "
        "Safe to run repeatedly; synced or typed weigh-ins on the same day win."
    )

    def add_arguments(self, parser):
        parser.add_argument("csv_path")
        parser.add_argument("--dry-run", action="store_true", help="Report only; change nothing.")

    def handle(self, csv_path, dry_run, **options):
        path = Path(csv_path)
        if not path.exists():
            raise CommandError(f"{path} does not exist.")
        user = get_user_model().objects.order_by("id").first()
        try:
            report = import_weigh_ins(
                path.read_text(encoding="utf-8-sig"), user=user, dry_run=dry_run
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        prefix = "Dry run: would import " if dry_run else "Imported "
        self.stdout.write(prefix + report.summary + ".")
        for problem in report.problems[:20]:
            self.stdout.write(f"  {problem}")

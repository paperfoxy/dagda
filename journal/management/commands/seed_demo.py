"""Fill an EMPTY database with a made-up year of Dagda, to see the pages full.

    DAGDA_DB_PATH=demo.sqlite3 uv run manage.py migrate
    DAGDA_DB_PATH=demo.sqlite3 uv run manage.py seed_demo
    DAGDA_DB_PATH=demo.sqlite3 uv run manage.py runserver

Log in as demo / dagda-demo. Refuses to touch a database that already has entries,
meals, workouts or other tracker data, so it can't mix with real data.
"""

from datetime import date

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from journal import demo


class Command(BaseCommand):
    help = "Fill an empty database with a made-up year of data (login demo / dagda-demo)."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=365, help="How many days back (365).")
        parser.add_argument(
            "--end", type=date.fromisoformat, help="Last day, YYYY-MM-DD (default today)."
        )
        parser.add_argument("--seed", type=int, default=7, help="Random seed (7).")

    def handle(self, days, end, seed, **options):
        if days < 1:
            raise CommandError("--days must be 1 or more.")
        db = settings.DATABASES["default"]["NAME"]
        found = demo.tables_with_data()
        if found:
            raise CommandError(
                f"{db} already has data ({', '.join(found)}). seed_demo only fills an empty "
                "database: point DAGDA_DB_PATH at a new file and run migrate first."
            )
        call_command("createcachetable")  # the login lockout lives there
        self.stdout.write(f"Seeding {days} days into {db} ...")
        counts = demo.seed(days=days, end=end, seed=seed, log=self.stdout.write)
        for key, value in sorted(counts.items()):
            self.stdout.write(f"  {key}: {value}")
        self.stdout.write(
            self.style.SUCCESS(f"Done. Log in as {demo.DEMO_USERNAME} / {demo.DEMO_PASSWORD}.")
        )

"""Write brigit's log to a file, to look through real entries (journal.export).

uv run python manage.py export_log                    # last 14 days, to the screen
uv run python manage.py export_log --days 30 --flagged -o brigit-log.md
"""

from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand

from journal import export


class Command(BaseCommand):
    help = "Export what was typed and what brigit did with it, as Markdown."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=export.DEFAULT_DAYS)
        parser.add_argument("--flagged", action="store_true", help="Only entries worth a look.")
        parser.add_argument("-o", "--output", help="File to write (default: the screen).")

    def handle(self, *args, days, flagged, output, **options):
        text = export.build(export.clean_days(days), only_flagged=flagged)
        if output:
            Path(output).write_text(text, encoding="utf-8")
            self.stdout.write(f"Wrote {output}")
        else:
            self.stdout.write(text)

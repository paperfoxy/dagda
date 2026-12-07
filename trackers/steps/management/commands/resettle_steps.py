"""File every saved step bucket again by the current rules and sum each day again."""

from django.core.management.base import BaseCommand

from trackers.steps import services


class Command(BaseCommand):
    help = "Re-file saved Health Connect step buckets and recount each day's phone total."

    def handle(self, *args, **options):
        changed = services.resettle()
        self.stdout.write(f"Recounted steps: {changed} day(s) changed.")

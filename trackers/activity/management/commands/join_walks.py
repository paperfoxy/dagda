"""Join watch walks and hikes the watch broke into pieces, over all history (new syncs
and the worker's tick do this by themselves)."""

from django.core.management.base import BaseCommand

from trackers.activity import pieces
from trackers.activity.models import Activity


class Command(BaseCommand):
    help = "Join watch walks and hikes closer than 30 minutes into one activity."

    def handle(self, *args, **options):
        before = Activity.objects.count()
        for pk in Activity.objects.order_by("started_at").values_list("pk", flat=True):
            a = Activity.objects.filter(pk=pk).first()
            if a is not None:
                pieces.join(a)
        joined = before - Activity.objects.count()
        self.stdout.write(f"Joined {joined} pieces into the walks before them.")

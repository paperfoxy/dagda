import time

from django.core.cache import cache
from django.core.management.base import BaseCommand

from journal.worker import ALERTS_SEEN_KEY, alerts_tick


class Command(BaseCommand):
    help = (
        "Run the alert checks and send waiting ntfy pushes once. The worker does this every "
        "minute; the systemd timer runs it with --if-worker-down so alerts (including "
        "'Entries stuck: is the worker running?') still go out when the worker is down."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--if-worker-down",
            type=int,
            metavar="MINUTES",
            help="Do nothing if the worker ran the checks within this many minutes.",
        )

    def handle(self, *args, if_worker_down=None, **options):
        if if_worker_down is not None:
            seen = cache.get(ALERTS_SEEN_KEY)
            if seen is not None and time.time() - seen < if_worker_down * 60:
                self.stdout.write("The worker is running the alert checks.")
                return
        alerts_tick()
        self.stdout.write("Ran the alert checks.")

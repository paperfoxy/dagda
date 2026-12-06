import signal
import threading

from django.core.management.base import BaseCommand

from agent.llm import SHUTDOWN, get_client
from journal.worker import process_one, run_forever


class Command(BaseCommand):
    help = "Process queued entries with the LLM. Run it as its own long-lived process."

    def add_arguments(self, parser):
        parser.add_argument(
            "--once", action="store_true", help="Process jobs until the queue is empty, then exit."
        )
        parser.add_argument("--poll", type=float, default=1.0, help="Seconds between polls.")

    def handle(self, *args, once=False, poll=1.0, **options):
        if once:
            client = get_client()
            count = 0
            while process_one(client):
                count += 1
            self.stdout.write(f"Processed {count} job(s).")
            return
        stop = threading.Event()

        def shut_down(*_):
            # Stop the loop and hang up on brigit: the job in hand goes back in the queue.
            stop.set()
            SHUTDOWN.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, shut_down)
        run_forever(stop, poll_seconds=poll)

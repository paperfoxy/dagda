"""Check Dagda can reach its calendar on the CalDAV server (Radicale), after setting it up.

    uv run python manage.py calendar_check          # connect, write and delete a test event
    uv run python manage.py calendar_check --sync   # then run one sync round
    uv run python manage.py calendar_check --create # first make the calendar at CALDAV_URL

Prints each step, so a wrong URL, password or Pangolin rule shows which part is to blame.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from trackers.calendar import sync
from trackers.calendar.models import own_calendar_name


class Command(BaseCommand):
    help = "Connect to the CalDAV calendar, write and delete a test event, optionally sync."

    def add_arguments(self, parser):
        parser.add_argument("--sync", action="store_true", help="Then run one sync round")
        parser.add_argument(
            "--create", action="store_true", help="Make the calendar at CALDAV_URL if missing"
        )

    def handle(self, *args, **options):
        if not sync.enabled():
            raise CommandError("CALDAV_URL is not set in .env.")
        url = sync.collection_url()
        self.stdout.write(f"Calendar: {url} as {settings.CALDAV_USERNAME or '(no user)'}")
        dav = sync.client()
        r = dav.request(url, "PROPFIND", headers={"Depth": "0"})
        if r.status == 404 and options.get("create"):
            body = sync.mkcalendar_body(own_calendar_name())
            made = dav.request(url, "MKCALENDAR", body, {"Content-Type": "application/xml"})
            if made.status >= 300:
                raise CommandError(f"Making the calendar failed: {made.status} {made.reason}")
            self.stdout.write(self.style.SUCCESS(f'0. Made the calendar "{own_calendar_name()}".'))
            r = dav.request(url, "PROPFIND", headers={"Depth": "0"})
        if r.status in (401, 403):
            raise CommandError(f"{r.status}: the username or password was refused.")
        if r.status == 404:
            raise CommandError("404: no calendar there. Run again with --create to make it.")
        if r.status >= 300:
            raise CommandError(f"{r.status} {r.reason} from the server.")
        self.stdout.write(self.style.SUCCESS("1. Reached the calendar."))
        name = own_calendar_name()
        if sync.ensure_name(dav, force=True):
            self.stdout.write(self.style.SUCCESS(f'   Renamed it "{name}" to match .env.'))
        else:
            self.stdout.write(f'   Named "{name}".')

        uid = f"dagda-check-{uuid.uuid4()}"
        href = f"{url}{uid}.ics"
        body = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Dagda//Check//EN\r\nBEGIN:VEVENT\r\n"
            f"UID:{uid}\r\nDTSTAMP:20260101T000000Z\r\nDTSTART:20260101T120000Z\r\n"
            "DTEND:20260101T121500Z\r\nSUMMARY:Dagda check\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
        )
        r = dav.put(href, body, {"Content-Type": "text/calendar; charset=utf-8"})
        if r.status >= 300:
            raise CommandError(f"Writing a test event failed: {r.status} {r.reason}")
        self.stdout.write(self.style.SUCCESS("2. Wrote a test event."))
        r = dav.request(href, "DELETE")
        if r.status >= 300:
            raise CommandError(f"Deleting the test event failed: {r.status} {r.reason}")
        self.stdout.write(self.style.SUCCESS("3. Deleted it again."))

        if options.get("sync"):
            result = sync.run()
            if not result["ok"]:
                raise CommandError(f"Sync failed: {result['error']}")
            self.stdout.write(
                self.style.SUCCESS(
                    f"4. Synced: pushed {result['pushed']}, took in {result['pulled']}."
                )
            )

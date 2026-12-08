"""Read-only calendars from .ics links (Phase 7, Ben 7 Dec: answer 4a). Off until a link
is added in Settings. Fetching one is an outbound call when the link is on the internet
(a Google calendar's secret address): only the link is sent, nothing of Dagda's.

Each refresh replaces the calendar's events with what the link holds. brigit sees them
(busy evenings for meal planning later) but can't change them.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from icalendar import Calendar as ICal

from trackers.calendar.models import Calendar, Event
from trackers.calendar.sync import from_ical

logger = logging.getLogger(__name__)

FEED_MINUTES = 30
TIMEOUT_S = 20
MAX_BYTES = 5_000_000


def _auth(url: str):
    """The Radicale login, for a link on the same server as Dagda's own calendar."""
    if settings.CALDAV_URL and urlsplit(url).netloc == urlsplit(settings.CALDAV_URL).netloc:
        return (settings.CALDAV_USERNAME, settings.CALDAV_PASSWORD)
    return None


def fetch(url: str) -> str:
    url = url.replace("webcal://", "https://", 1)
    r = requests.get(url, timeout=TIMEOUT_S, auth=_auth(url), headers={"Accept": "text/calendar"})
    r.raise_for_status()
    if len(r.content) > MAX_BYTES:
        raise ValueError("That calendar is too big (over 5 MB).")
    return r.content.decode(r.encoding or "utf-8", errors="replace")


def _split(text: str) -> list[str]:
    """One small iCalendar per event: its main entry, its changed dates, and the time
    zones, so each row can work out its own repeats."""
    cal = ICal.from_ical(text)
    zones = [c for c in cal.subcomponents if c.name == "VTIMEZONE"]
    by_uid = defaultdict(list)
    for c in cal.walk("VEVENT"):
        by_uid[str(c.get("UID", ""))].append(c)
    out = []
    for parts in by_uid.values():
        one = ICal()
        one.add("prodid", "-//Dagda//Feed//EN")
        one.add("version", "2.0")
        for c in [*zones, *parts]:
            one.add_component(c)
        out.append(one.to_ical().decode())
    return out


def refresh(cal: Calendar) -> int:
    """Fetch one read-only calendar and replace its events. Returns how many."""
    try:
        pieces = _split(fetch(cal.feed_url))
    except Exception as exc:  # noqa: BLE001 - shown in Settings
        Calendar.objects.filter(pk=cal.pk).update(last_error=str(exc)[:500] or "failed")
        logger.warning("Calendar feed %s failed: %s", cal.name, exc)
        return 0
    # a kind picked for a feed's event (by brigit or you) survives the refresh (Ben, 8 Dec)
    known = {
        uid: (kind, queued)
        for uid, kind, queued in Event.objects.filter(calendar=cal, needs_kind=False).values_list(
            "uid", "kind", "kind_queued_at"
        )
    }
    asked = dict(
        Event.objects.filter(calendar=cal, needs_kind=True)
        .exclude(kind_queued_at=None)
        .values_list("uid", "kind_queued_at")
    )
    rows = []
    for text in pieces:
        fields = from_ical(text)
        if fields is None:
            continue
        uid = fields.pop("uid") or f"feed-{len(rows)}"
        key = f"feed{cal.pk}:{uid}"[:255]
        if fields["needs_kind"] and key in known:
            fields["kind"], fields["needs_kind"] = known[key][0], False
        fields["kind_queued_at"] = asked.get(key)
        rows.append(
            Event(
                calendar=cal,
                uid=key,
                source=Event.Source.FEED,
                ical=text,
                dirty=False,
                **fields,
            )
        )
    with transaction.atomic():
        Event.objects.filter(calendar=cal).delete()
        Event.objects.bulk_create(rows)
        Calendar.objects.filter(pk=cal.pk).update(last_synced_at=timezone.now(), last_error="")
    return len(rows)


def refresh_all() -> int:
    return sum(refresh(c) for c in Calendar.objects.exclude(feed_url="").filter(shown=True))

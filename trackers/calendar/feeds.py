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
from trackers.calendar.sync import from_ical, save_with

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
    # events are updated in place by uid, so ids (and brigit's open questions about
    # them) last, and a category set in Dagda is kept (Ben, 8 Dec)
    old = {e.uid: e for e in Event.objects.filter(calendar=cal)}
    rows, seen = [], set()
    for text in pieces:
        fields = from_ical(text)
        if fields is None:
            continue
        uid = f"feed{cal.pk}:{fields.pop('uid') or f'feed-{len(rows)}'}"[:255]
        if uid in seen:
            continue
        seen.add(uid)
        e = old.get(uid)
        if e is None:
            e = Event(calendar=cal, uid=uid, source=Event.Source.FEED)
        elif fields["category"] is None and e.category_id:
            fields.pop("category")
            fields.pop("also")
        if fields.get("category", 1) is None and e.category_id is None and cal.default_category_id:
            fields["category"] = cal.default_category  # Q2, review 5
        e.ical, e.dirty = text, False
        rows.append((e, fields))
    with transaction.atomic():
        Event.objects.filter(calendar=cal).exclude(uid__in=seen).delete()
        for e, fields in rows:
            save_with(e, fields)
        Calendar.objects.filter(pk=cal.pk).update(last_synced_at=timezone.now(), last_error="")
    return len(rows)


def file_under_default(cal: Calendar) -> int:
    """Put this calendar's uncategorised events in its default category (Q2, review 5).
    Returns how many."""
    if cal.default_category_id is None:
        return 0
    return Event.objects.filter(calendar=cal, category__isnull=True).update(
        category=cal.default_category, category_left=False
    )


def refresh_all() -> int:
    return sum(refresh(c) for c in Calendar.objects.exclude(feed_url="").filter(shown=True))

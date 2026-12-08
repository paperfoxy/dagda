"""Two-way CalDAV sync with one calendar on a CalDAV server (Radicale), Phase 7 0.7.2.

Dagda keeps its own copy of every event, so pages and brigit never wait on the network.
- A change made here is pushed straight away (PUT with If-Match on the ETag, so it never
  overwrites something changed on the phone a moment before). If the server can't be
  reached the event stays `dirty` and the next round pushes it.
- Every few minutes the worker asks for what changed since last time (a sync token):
  new, moved and deleted phone events come back cheaply.
- If both sides changed an event between rounds, the phone's version wins and an alert
  names what was lost (Ben, 7 Dec).

Set CALDAV_URL to the calendar's own address (e.g. http://docker.lan:5232/ben/dagda/)
with CALDAV_USERNAME and CALDAV_PASSWORD. With no CALDAV_URL nothing syncs.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote, urljoin

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from icalendar import Calendar as ICal
from icalendar import Event as IEvent
from icalendar import vRecur

from trackers.calendar.models import Calendar, Event, PendingDelete, own_calendar_name

logger = logging.getLogger(__name__)

PRODID = "-//Dagda//Calendar//EN"
TIMEOUT_S = 20


class SyncError(Exception):
    pass


def enabled() -> bool:
    return bool(settings.CALDAV_URL)


def collection_url() -> str:
    url = settings.CALDAV_URL
    return url if url.endswith("/") else url + "/"


def client():
    import caldav

    return caldav.DAVClient(
        url=collection_url(),
        username=settings.CALDAV_USERNAME or None,
        password=settings.CALDAV_PASSWORD or None,
        timeout=TIMEOUT_S,
        require_tls=collection_url().startswith("https:"),
    )


# -- iCalendar ------------------------------------------------------------------------------


def _vevent(cal: ICal) -> IEvent | None:
    """The main VEVENT: the one without a RECURRENCE-ID (a repeat's changed date)."""
    events = [c for c in cal.walk("VEVENT")]
    plain = [c for c in events if "RECURRENCE-ID" not in c]
    return (plain or events or [None])[0]


def _set(component, name: str, value) -> None:
    component.pop(name, None)
    if value not in (None, "", []):
        component.add(name, value)


def to_ical(e: Event) -> str:
    """The event as iCalendar text: the server's copy with Dagda's fields written over
    it, so alarms and anything else Dagda doesn't use are kept."""
    cal, vevent = None, None
    if e.ical:
        try:
            cal = ICal.from_ical(e.ical)
            vevent = _vevent(cal)
        except ValueError:
            cal = None
    if cal is None or vevent is None:
        cal = ICal()
        cal.add("prodid", PRODID)
        cal.add("version", "2.0")
        vevent = IEvent()
        cal.add_component(vevent)
    now = timezone.now()
    _set(vevent, "uid", e.uid)
    _set(vevent, "dtstamp", now)
    _set(vevent, "last-modified", now)
    _set(vevent, "summary", e.title)
    if e.all_day:
        _set(vevent, "dtstart", e.first_day)
        _set(vevent, "dtend", e.last_day + timedelta(days=1))
    else:
        _set(vevent, "dtstart", e.start.astimezone(UTC))
        _set(vevent, "dtend", e.end.astimezone(UTC))
    vevent.pop("DURATION", None)
    _set(vevent, "location", e.location)
    _set(vevent, "description", e.notes)
    _set(vevent, "categories", [c.name for c in e.cats] or None)
    _set(vevent, "rrule", vRecur.from_ical(e.rrule) if e.rrule else None)
    return cal.to_ical().decode()


def _aware(value) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:  # "floating" time: the phone's local time
            return timezone.make_aware(value)
        return value
    return datetime.combine(value, datetime.min.time(), timezone.get_current_timezone())


def from_ical(text: str) -> dict | None:
    """Dagda's fields from a server copy, or None if it holds no event (a to-do)."""
    try:
        vevent = _vevent(ICal.from_ical(text))
    except ValueError:
        return None
    if vevent is None or "DTSTART" not in vevent:
        return None
    start_raw = vevent.decoded("DTSTART")
    all_day = isinstance(start_raw, date) and not isinstance(start_raw, datetime)
    start = _aware(start_raw)
    if "DTEND" in vevent:
        end = _aware(vevent.decoded("DTEND"))
    elif "DURATION" in vevent:
        end = start + vevent.decoded("DURATION")
    else:
        end = start + (timedelta(days=1) if all_day else timedelta(0))
    groups = vevent.get("CATEGORIES") or []
    groups = groups if isinstance(groups, list) else [groups]
    names = [str(c).strip() for g in groups for c in getattr(g, "cats", [g])]
    # a category typed on the phone is the person's own: an unknown one is made, with its
    # own colour (Ben, 8 Dec)
    from trackers.calendar.categories import get_or_make

    cats: list = []
    for n in names:
        if n and all(c.name.casefold() != n.casefold() for c in cats):
            cats.append(get_or_make(n)[0])
    category = cats[0] if cats else None
    rrule = vevent.get("RRULE")
    return {
        "uid": str(vevent.get("UID", "")),
        "title": str(vevent.get("SUMMARY", "")).strip()[:200] or "(no title)",
        "start": start,
        "end": max(end, start),
        "all_day": all_day,
        "location": str(vevent.get("LOCATION", "")).strip()[:200],
        "notes": str(vevent.get("DESCRIPTION", "")).strip(),
        "category": category,
        "also": cats[1:],
        "rrule": rrule.to_ical().decode()[:300] if rrule else "",
    }


def _keep_local(e: Event, fields: dict) -> dict:
    """A category set here (by brigit or by hand) survives a server copy that has none."""
    fields = dict(fields)
    if fields.get("category") is None and e.category_id:
        fields.pop("category", None)
        fields.pop("also", None)
    return fields


def _differs(e: Event, fields: dict) -> list[str]:
    fields = _keep_local(e, fields)
    skip = {"uid", "also"}
    out = [k for k, v in fields.items() if k not in skip and getattr(e, k) != v]
    if "also" in fields and {c.pk for c in fields["also"]} != {c.pk for c in e.cats[1:]}:
        out.append("also")
    return out


def save_with(e: Event, fields: dict) -> None:
    """Set a server copy's fields on an event and save it, categories included."""
    also = fields.pop("also", None)
    for k, v in fields.items():
        setattr(e, k, v)
    e.save()
    if also is not None:
        e.also.set(also)


# -- push -----------------------------------------------------------------------------------


def _etag(response) -> str:
    return response.headers.get("ETag") or response.headers.get("etag") or ""


def _href_for(e: Event) -> str:
    return urljoin(collection_url(), quote(e.uid.replace("/", "_"), safe="") + ".ics")


def _fetch(dav, href: str) -> tuple[str, str] | None:
    r = dav.request(href, "GET")
    if r.status == 404:
        return None
    if r.status >= 300:
        raise SyncError(f"GET {href}: {r.status}")
    return r.raw if isinstance(r.raw, str) else r.raw.decode(), _etag(r)


def _lost(e: Event, what: str) -> None:
    from agent.contract import AlertEvent
    from alerts.service import notify

    notify(
        "calendar.conflict",
        AlertEvent(
            f"{e.title}: {what}",
            url=f"/calendar/?d={e.first_day.isoformat()}#event-{e.pk}",
            dedupe=f"conflict{e.pk}-{timezone.now():%Y%m%d%H%M}",
        ),
    )


def _take_remote(e: Event, text: str, etag: str, href: str) -> None:
    fields = from_ical(text)
    if fields is None:
        return
    fields.pop("uid")
    e.ical, e.etag, e.href, e.dirty = text, etag, href, False
    save_with(e, _keep_local(e, fields))


def push(e: Event, dav=None) -> None:
    """Send one changed event to the server: write it, or delete it if cancelled."""
    if not enabled() or not e.calendar.is_default:
        return
    dav = dav or client()
    if e.cancelled_at:
        if e.href:
            r = dav.request(e.href, "DELETE", headers={"If-Match": e.etag} if e.etag else {})
            if r.status == 412:  # changed on the phone since: theirs wins, so un-cancel
                got = _fetch(dav, e.href)
                if got:
                    e.cancelled_at, e.cancelled_by_entry, e.cancelled_by_job = None, None, None
                    _take_remote(e, got[0], got[1], e.href)
                    _lost(e, "it was changed on your phone, so it wasn't cancelled.")
                    return
            elif r.status >= 300 and r.status != 404:
                raise SyncError(f"DELETE {e.title}: {r.status}")
        Event.objects.filter(pk=e.pk).update(href="", etag="", dirty=False)
        return
    href = e.href or _href_for(e)
    headers = {"Content-Type": "text/calendar; charset=utf-8"}
    headers.update({"If-Match": e.etag} if e.href and e.etag else {"If-None-Match": "*"})
    body = to_ical(e)
    r = dav.put(href, body, headers)
    if r.status == 412:
        got = _fetch(dav, href)
        if got is None:  # deleted on the phone: put it back as new
            r = dav.put(href, body, {"Content-Type": headers["Content-Type"]})
        else:
            _take_remote(e, got[0], got[1], href)
            _lost(e, "changed here and on your phone; the phone's version was kept.")
            return
    if r.status >= 300:
        raise SyncError(f"PUT {e.title}: {r.status} {r.reason}")
    etag = _etag(r)
    if not etag:
        got = _fetch(dav, href)
        etag = got[1] if got else ""
    Event.objects.filter(pk=e.pk).update(href=href, etag=etag, ical=body, dirty=False)


def flush(dav=None) -> int:
    """Push every event changed here, and delete what was removed. Returns how many."""
    if not enabled():
        return 0
    dav = dav or client()
    done = 0
    for gone in PendingDelete.objects.all():
        r = dav.request(gone.href, "DELETE", headers={"If-Match": gone.etag} if gone.etag else {})
        if r.status >= 300 and r.status not in (404, 412):
            raise SyncError(f"DELETE {gone.title}: {r.status}")
        gone.delete()  # 412: changed on the phone since, so leave it there
        done += 1
    for e in Event.objects.filter(dirty=True, calendar__is_default=True).select_related("calendar"):
        push(e, dav)
        done += 1
    return done


def push_quietly(e: Event) -> None:
    """Try to push now; if the server can't be reached, the next round will."""
    if not enabled():
        return
    try:
        push(e)
    except Exception as exc:  # noqa: BLE001 - network, auth, server: all retried later
        logger.warning("CalDAV push of event %s failed: %s", e.pk, exc)


def flush_quietly() -> None:
    if not enabled():
        return
    try:
        flush()
    except Exception as exc:  # noqa: BLE001
        logger.warning("CalDAV flush failed: %s", exc)


# -- pull -----------------------------------------------------------------------------------


def _changes(dav, token: str):
    import caldav

    cal = caldav.Calendar(client=dav, url=collection_url())
    try:
        return cal.objects_by_sync_token(sync_token=token or None, load_objects=True), False
    except Exception:  # noqa: BLE001 - the server forgot the token: start again
        if not token:
            raise
        return cal.objects_by_sync_token(sync_token=None, load_objects=True), True


def pull(dav=None) -> int:
    """Take in what changed on the server since the last round. Returns how many."""
    if not enabled():
        return 0
    dav = dav or client()
    home = Calendar.default()
    changes, full = _changes(dav, home.sync_token)
    seen: set[str] = set()
    count = 0
    for obj in changes:
        href = str(obj.url)
        seen.add(href)
        e = Event.objects.filter(href=href).first()
        if obj.data is None:  # deleted on the server
            if e and not e.cancelled_at:
                e.cancelled_at, e.href, e.etag, e.dirty = timezone.now(), "", "", False
                e.save()
                count += 1
            continue
        text = obj.data if isinstance(obj.data, str) else obj.data.decode()
        etag = str(obj.props.get("{DAV:}getetag", "")) if getattr(obj, "props", None) else ""
        fields = from_ical(text)
        if fields is None:
            continue
        if e is None and fields["uid"]:
            e = Event.objects.filter(uid=fields["uid"]).first()
        if e is None:
            uid = fields.pop("uid") or href
            new = Event(
                calendar=home,
                uid=uid,
                source=Event.Source.PHONE,
                href=href,
                etag=etag,
                ical=text,
                dirty=False,
            )
            save_with(new, fields)
            count += 1
            continue
        if e.etag and etag and e.etag == etag:
            continue  # our own push coming back
        if e.dirty and _differs(e, {k: v for k, v in fields.items() if k != "uid"}):
            _lost(e, "changed here and on your phone; the phone's version was kept.")
        if e.cancelled_at:  # cancelled here, but the phone still has it and changed it
            e.cancelled_at, e.cancelled_by_entry, e.cancelled_by_job = None, None, None
        _take_remote(e, text, etag, href)
        count += 1
    if full:  # a fresh start: anything we hold that the server no longer has went
        gone = Event.objects.filter(calendar=home, cancelled_at__isnull=True, dirty=False)
        gone = gone.exclude(href="").exclude(href__in=seen)
        count += gone.update(cancelled_at=timezone.now(), href="", etag="")
    Calendar.objects.filter(pk=home.pk).update(sync_token=str(changes.sync_token or ""))
    return count


# -- the calendar's name ----------------------------------------------------------------------

_named: tuple[str, str] | None = None  # (url, name) last checked on the server here


def _xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def mkcalendar_body(name: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<C:mkcalendar xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav">'
        f"<D:set><D:prop><D:displayname>{_xml(name)}</D:displayname></D:prop></D:set>"
        "</C:mkcalendar>"
    )


def server_name(dav) -> str:
    """The calendar's display name on the server ("" if it has none)."""
    import caldav

    return caldav.Calendar(client=dav, url=collection_url()).get_display_name() or ""


def ensure_name(dav, force: bool = False) -> bool:
    """Give the calendar on the server the name from .env (own_calendar_name), so the
    phone shows the same name as Dagda. Checked once per process and name (a changed .env
    needs a restart anyway), or every time with force. Returns True if it renamed it."""
    global _named
    name = own_calendar_name()
    if _named == (collection_url(), name) and not force:
        return False
    renamed = False
    if server_name(dav) != name:
        body = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<D:propertyupdate xmlns:D="DAV:"><D:set><D:prop>'
            f"<D:displayname>{_xml(name)}</D:displayname>"
            "</D:prop></D:set></D:propertyupdate>"
        )
        r = dav.request(collection_url(), "PROPPATCH", body, {"Content-Type": "application/xml"})
        if r.status >= 300:
            raise RuntimeError(f"Naming the calendar failed: {r.status} {r.reason}")
        renamed = True
    _named = (collection_url(), name)
    return renamed


# -- a round --------------------------------------------------------------------------------


def run(now: datetime | None = None) -> dict:
    """One sync round: push what changed here, then pull what changed there. Records the
    result on the calendar for Settings and the sync-failing alert."""
    now = now or timezone.now()
    if not enabled():
        return {"ok": False, "error": "CALDAV_URL is not set."}
    home = Calendar.default()
    try:
        dav = client()
        ensure_name(dav)
        # each push is saved as it lands, so a pull that fails afterwards can't roll back
        # the record of what the server already has (review 5: false conflict alerts)
        pushed = flush(dav)
        with transaction.atomic():
            pulled = pull(dav)
    except Exception as exc:  # noqa: BLE001 - shown in Settings and alerted on
        message = str(exc) or type(exc).__name__
        Calendar.objects.filter(pk=home.pk).update(
            last_error=message[:500], failing_since=home.failing_since or now
        )
        logger.warning("CalDAV sync failed: %s", message)
        return {"ok": False, "error": message}
    Calendar.objects.filter(pk=home.pk).update(
        last_synced_at=now, last_error="", failing_since=None
    )
    return {"ok": True, "pushed": pushed, "pulled": pulled}

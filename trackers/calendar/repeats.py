"""Repeating events (Phase 7). An event with a repeat rule is one row; its dates are
worked out when shown. Ben (7 Dec, option a): every repeat made on the phone shows,
with the dates the phone skipped or moved; brigit makes simple ones (weekly, every few
weeks, monthly); a change in Dagda changes the whole series, and one date of a series
is changed on the phone."""

from __future__ import annotations

import copy
import re
from datetime import date, datetime, timedelta

import recurring_ical_events
from django.utils import timezone
from icalendar import Calendar as ICal

from trackers.calendar.models import Event

WEEKDAY_CODES = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
REPEATS = (
    "weekly",
    "every 2 weeks",
    "every 3 weeks",
    "every 4 weeks",
    "monthly on the date",
    "monthly on the weekday",
)


def rule_for(repeat: str, first: date, until: date | None) -> str:
    """An RRULE from one of REPEATS, starting on `first`."""
    if repeat == "weekly":
        rule = "FREQ=WEEKLY"
    elif repeat.startswith("every ") and repeat.endswith(" weeks"):
        rule = f"FREQ=WEEKLY;INTERVAL={int(repeat.split()[1])}"
    elif repeat == "monthly on the date":
        rule = f"FREQ=MONTHLY;BYMONTHDAY={first.day}"
    elif repeat == "monthly on the weekday":
        nth = (first.day - 1) // 7 + 1
        nth = -1 if nth == 5 else nth  # a 5th Friday is the last Friday
        rule = f"FREQ=MONTHLY;BYDAY={nth}{WEEKDAY_CODES[first.weekday()]}"
    else:
        raise ValueError(f"Unknown repeat {repeat!r}: use one of {', '.join(REPEATS)}.")
    if until:
        rule += f";UNTIL={until:%Y%m%d}T235959Z"
    return rule


def moved_rule(rule: str, day: date) -> str:
    """A monthly rule names its date or weekday, so it follows the series to a new first
    date (keeping any end). Other rules don't name a date and stay as they are."""
    if not rule.startswith("FREQ=MONTHLY"):
        return rule
    kind = "monthly on the weekday" if "BYDAY" in rule else "monthly on the date"
    until = re.search(r"UNTIL=(\d{8})", rule)
    last = date(int(until[1][:4]), int(until[1][4:6]), int(until[1][6:])) if until else None
    return rule_for(kind, day, last)


def describe_rule(rule: str) -> str:
    """ "repeats weekly", "repeats every 2 weeks", "repeats monthly" """
    parts = dict(p.split("=", 1) for p in rule.split(";") if "=" in p)
    freq = parts.get("FREQ", "").lower()
    interval = int(parts.get("INTERVAL", "1") or 1)
    unit = {"daily": "day", "weekly": "week", "monthly": "month", "yearly": "year"}.get(freq)
    if not unit:
        return "repeats"
    text = f"repeats {freq}" if interval == 1 else f"repeats every {interval} {unit}s"
    if "UNTIL" in parts:
        text += f" until {parts['UNTIL'][6:8]}/{parts['UNTIL'][4:6]}"
    return text


def _text(e: Event) -> str:
    """The series as iCalendar: the server's copy (with the phone's skipped and moved
    dates) when there is one, else made from the row."""
    if e.ical and not e.dirty:
        return e.ical
    from trackers.calendar.sync import to_ical

    return to_ical(e)


def occurrences(e: Event, start: datetime, end: datetime) -> list[Event]:
    """The event's dates that touch start..end, each a copy of the row (same pk) with
    its own start and end. A row with no rule is itself, if it touches the window."""
    if not e.rrule:
        return [e] if e.start < end and e.end > start else []
    try:
        found = recurring_ical_events.of(ICal.from_ical(_text(e))).between(start, end)
    except Exception:  # noqa: BLE001 - a rule we cannot read: show the first date only
        return [e] if e.start < end and e.end > start else []
    out = []
    for item in found:
        one = copy.copy(e)
        s, f = item.decoded("DTSTART"), item.decoded("DTEND") if "DTEND" in item else None
        one.start = _aware(s)
        one.end = _aware(f) if f is not None else one.start + (e.end - e.start)
        if "SUMMARY" in item:
            one.title = str(item["SUMMARY"])
        one.is_repeat = True
        out.append(one)
    return out


def _aware(value) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else timezone.make_aware(value)
    return datetime.combine(value, datetime.min.time(), timezone.get_current_timezone())


def series_starting_before(end: datetime):
    return Event.objects.live().exclude(rrule="").filter(start__lt=end)


def expand(start: datetime, end: datetime, plain) -> list[Event]:
    """Plain events in the window plus every repeat's dates in it, in time order."""
    rows = list(plain)
    for series in series_starting_before(end).select_related("calendar"):
        rows += occurrences(series, start, end)
    return sorted(rows, key=lambda e: (e.start, e.pk))


def next_date(e: Event, after: datetime) -> datetime | None:
    found = occurrences(e, after, after + timedelta(days=400))
    return found[0].start if found else None

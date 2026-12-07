"""Dagda's day: when it starts, and which day a moment belongs to.

By default the day runs 05:00 to 05:00 local time, so a snack at 01:00 counts to the
day before. Settings can switch it back to midnight (Profile.day_starts_late). Use
these helpers instead of `timezone.localdate()` or `.date()` on a local datetime
wherever "which day" matters.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from time import monotonic

from django.utils import timezone

LATE_START_HOUR = 5  # the hour the day starts when the setting is on

# Read once per few seconds, not per call: pages ask for the day of every row. Other
# worker processes pick up a change within CACHE_SECONDS.
CACHE_SECONDS = 10
_cached: tuple[float, int] | None = None


def start_hour() -> int:
    """The hour Dagda's day starts: 5 with the setting on (the default), else 0."""
    global _cached
    now = monotonic()
    if _cached is None or now - _cached[0] > CACHE_SECONDS:
        from journal.models import Profile

        profile = Profile.objects.order_by("-updated_at").only("day_starts_late").first()
        late = True if profile is None else profile.day_starts_late
        _cached = (now, LATE_START_HOUR if late else 0)
    return _cached[1]


def forget() -> None:
    """Drop the cached setting (after Profile changes)."""
    global _cached
    _cached = None


# Dates outside this range come only from hand-edited URLs, and adding a week or a day to
# date.min or date.max overflows, so pages treat them as no date at all.
EARLIEST = date(1900, 1, 1)
LATEST = date(2999, 12, 31)


def parse_day(value: str | None) -> date | None:
    """A YYYY-MM-DD date from a URL, or None if it isn't one Dagda can show."""
    try:
        day = date.fromisoformat(value or "")
    except (TypeError, ValueError):
        return None
    return day if EARLIEST <= day <= LATEST else None


def week_start(day: date) -> date:
    """The Monday of the week a day is in."""
    return day - timedelta(days=day.weekday())


def heatmap_first(today: date, selected: date, weeks: int, keep: date | None = None) -> date:
    """The Monday a heatmap of `weeks` columns starts on. It ends on this week, and only
    scrolls (Ben, 7 Dec) when the drum's selected week goes past an edge: then just far
    enough to put that week on the edge it crossed. `keep` is the window the page showed
    before the drum turned (the X-Heat-From header), so it stays put while the selected
    week is still inside it."""
    if keep:
        first = week_start(keep)
    else:
        first = max(week_start(today), selected) - timedelta(weeks=weeks - 1)
    if selected < first:
        return selected
    if selected > first + timedelta(weeks=weeks - 1):
        return selected - timedelta(weeks=weeks - 1)
    return first


def heat_keep(request) -> date | None:
    """The heatmap window the page had before this swap (sent by static/js/drum.js)."""
    return parse_day(request.headers.get("X-Heat-From"))


def start_time() -> time:
    return time(start_hour())


def day_of(moment: datetime) -> date:
    """The day this moment counts towards (aware datetimes are read in local time)."""
    if timezone.is_aware(moment):
        moment = timezone.localtime(moment)
    return (moment - timedelta(hours=start_hour())).date()


def today(now: datetime | None = None) -> date:
    """Today in Dagda's sense: before the day starts it is still yesterday."""
    return day_of(now or timezone.now())


def bounds(day: date) -> tuple[datetime, datetime]:
    """The aware [start, end) of a Dagda day in local time."""
    start = day_start(day)
    return start, day_start(day + timedelta(days=1))


def day_start(day: date) -> datetime:
    """When this Dagda day begins, aware, local time."""
    return datetime.combine(day, start_time(), timezone.get_current_timezone())


def at_on(day: date, at: time) -> datetime:
    """The moment a clock time happens within a Dagda day: times before the day start
    are early the next calendar morning (01:00 on Saturday is Sunday 01:00)."""
    when = day + timedelta(days=1) if at < start_time() else day
    return datetime.combine(when, at, timezone.get_current_timezone())


def sort_key(at: time) -> tuple[bool, time]:
    """Order clock times within a Dagda day: 01:00 comes after 23:00."""
    return (at < start_time(), at)

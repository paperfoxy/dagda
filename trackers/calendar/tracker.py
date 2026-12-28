"""Calendar tracker (Phase 7, plan doc https://claude.ai/artifact/TEmeDDn9F55P8rFWfP2MmC).

Ben's answers (7 Dec): no time given means ask ("What time?", earlier times of the same
event as buttons, "Make it all-day" last); no length means the last same-named event's
length, else an hour, without asking; "next <weekday>" is asked about; a time between
midnight and 5am on a relative day ("Saturday 1am") is asked about; clashes are added
anyway and named in the result. Python resolves every date word: brigit never counts days.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from typing import Literal

from django.urls import reverse
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent import spoken
from agent.amounts import _answers, _entry_text, typed_numbers, was_typed
from agent.contract import (
    AlertEvent,
    AlertParam,
    AlertType,
    EntryRecord,
    Tool,
    ToolContext,
    ToolResult,
    Tracker,
    Widget,
)
from agent.dates import FUTURE_DATE_WORDS, WEEKDAYS, AmbiguousDate, resolve_event_date
from agent.prompts import ALL_DAY, ALL_DAY_RULE
from journal.revisions import keep
from trackers.calendar import feeds, repeats, services, sorting, sync
from trackers.calendar.models import Calendar, Event, Holiday

CLOCK = "HH:MM, 24-hour (3pm = 15:00)"
Repeat = Literal[
    "none",
    "weekly",
    "every 2 weeks",
    "every 3 weeks",
    "every 4 weeks",
    "monthly on the date",
    "monthly on the weekday",
]
_REPEAT_WORDS = re.compile(
    r"\b(every|each|weekly|fortnightly|monthly|a week|a month)\b", re.IGNORECASE
)
SMALL_HOURS_END = 5  # 00:00 to 04:59 on "Saturday" could be either night (Ben, 7 Dec)
_ALL_DAY_WORDS = re.compile(r"\ball[- ]day\b|\bwhole day\b", re.IGNORECASE)
_WORD_TIMES = {"noon": 12, "midday": 12, "midnight": 0}
_EXPLICIT_DATE = re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}|[a-z]{3,}\s+\d|\d\s*[a-z]{3,}")


def _check_time(value: str | None) -> str | None:
    if value is not None and not re.fullmatch(r"\d{1,2}:\d{2}", value):
        raise ValueError("times must look like 15:00")
    return value


class AddEventArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(description='Short, in their words ("Dentist", "Dinner at Sam\'s")')
    date: str = Field(description=f"The day it's on: {FUTURE_DATE_WORDS}")
    start_time: str | None = Field(default=None, description=f"When it starts: {CLOCK}")
    end_time: str | None = Field(default=None, description=f"When it ends, if given: {CLOCK}")
    minutes: int | None = Field(
        default=None, gt=0, le=60 * 24 * 14, description="How long, if given instead of an end"
    )
    all_day: bool = Field(default=False, description="Only if they said all day, or chose it")
    end_date: str | None = Field(
        default=None,
        description="Last day, for something over several days (a festival, a "
        "trip). Days off work go in set_holiday",
    )
    location: str = Field(default="", description="Where, if they said")
    notes: str = Field(default="", description="Anything else they said about it")
    category: str = Field(
        default="",
        description="Its category: one the person named or picked, or a known one it clearly "
        "is. Several are fine, separated by commas (main one first)",
    )
    repeat: Repeat = Field(
        default="none",
        description='Only if they said it repeats ("every Thursday", "fortnightly", '
        '"first Monday of the month" = monthly on the weekday)',
    )
    repeat_until: str | None = Field(
        default=None, description=f"Last date it repeats, if they said: {FUTURE_DATE_WORDS}"
    )

    @field_validator("start_time", "end_time")
    @classmethod
    def _time(cls, value: str | None) -> str | None:
        return _check_time(value)


class FindEventsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str | None = Field(default=None, description=f"First day to list: {FUTURE_DATE_WORDS}")
    days: int = Field(default=7, ge=1, le=90, description="How many days to list from it")
    text: str = Field(default="", description="Words to look for in the title or place (any date)")


class HolidayArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: str = Field(description=f"First day off: {FUTURE_DATE_WORDS}")
    last_date: str | None = Field(
        default=None, description="Last day off, for a run of days (same words); blank = one day"
    )
    off: bool = Field(default=True, description="false to make them working days again")


class EventIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: int = Field(description="The id from find_events")


class CategoryArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: int = Field(description="The id from find_events or the task")
    category: str = Field(description="One of the person's categories, or their answer")


class UpdateEventArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: int = Field(description="The id from find_events")
    title: str | None = Field(default=None, description="New title, only if they renamed it")
    date: str | None = Field(default=None, description=f"New day: {FUTURE_DATE_WORDS}")
    start_time: str | None = Field(default=None, description=f"New start: {CLOCK}")
    end_time: str | None = Field(default=None, description=f"New end: {CLOCK}")
    minutes: int | None = Field(default=None, gt=0, le=60 * 24 * 14, description="New length")
    all_day: bool | None = Field(
        default=None, description="true to make it all-day, false to give it times"
    )
    location: str | None = Field(default=None, description="New place, only if they gave one")
    notes: str | None = Field(default=None, description="New notes, replacing the old ones")
    category: str | None = Field(default=None, description="New category, as for add_event")

    @field_validator("start_time", "end_time")
    @classmethod
    def _time(cls, value: str | None) -> str | None:
        return _check_time(value)


# -- guards -------------------------------------------------------------------------------


def _said(ctx: ToolContext) -> str:
    """Everything the person said: the entry, what they meant, and answers."""
    if ctx.entry is None:
        return ""
    return " ".join([_entry_text(ctx), *_answers(ctx)])


def _answered(ctx: ToolContext) -> bool:
    return bool(ctx.entry is not None and _answers(ctx))


def _chose_all_day(ctx: ToolContext) -> bool:
    if ctx.entry is None:
        return True
    return bool(_ALL_DAY_WORDS.search(_said(ctx))) or any(
        a.strip().casefold() == ALL_DAY.casefold() for a in _answers(ctx)
    )


def _parse(value: str) -> time:
    hours, minutes = (int(p) for p in value.split(":"))
    if hours > 23 or minutes > 59:
        raise ValueError(f"{value} is not a real time of day.")
    return time(hours, minutes)


_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
# Numbers that name a day, not a time (review 5: "dentist on the 9th" is not 09:00).
_DATE_NUMBERS = re.compile(
    r"\d{4}-\d{1,2}-\d{1,2}"
    r"|\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b"
    r"|(?<!\d)\d{1,2}(?:st|nd|rd|th)\b"
    rf"|\b\d{{1,2}}\s+(?:of\s+)?{_MONTH}(?:\s+\d{{4}})?"
    rf"|\b{_MONTH}\s+\d{{1,2}}\b(?:\s+\d{{4}})?"
    r"|\bin\s+\d+\s+(?:days?|weeks?|months?)\b",
    re.IGNORECASE,
)


def _clock_times(text: str) -> set[tuple[int, int]]:
    """Every (hour, minute) the text could name: 15:30, 3.30pm, 3pm, half 3, quarter to
    4, "at 7", 2030, noon. Hours are as typed (3 may be 03:00 or 15:00)."""
    text = _DATE_NUMBERS.sub(" ", spoken.clock_digits(text))
    out: set[tuple[int, int]] = set()
    for h, m in re.findall(r"(?<!\d)(\d{1,2})[:.](\d{2})(?!\d)", text):
        out.add((int(h), int(m)))
    text = re.sub(r"(?<!\d)\d{1,2}[:.]\d{2}(?!\d)", " ", text)
    for h in re.findall(r"\bhalf\s+(?:past\s+)?(\d{1,2})\b", text):
        out.add((int(h), 30))
    for h in re.findall(r"\bquarter\s+past\s+(\d{1,2})\b", text):
        out.add((int(h), 15))
    for h in re.findall(r"\bquarter\s+to\s+(\d{1,2})\b", text):
        out.add(((int(h) - 1) % 24, 45))
    for n in re.findall(r"(?<![\d.])(\d{1,4})(?![\d])", text):
        n = int(n)
        if n <= 24:
            out.add((n % 24, 0))
        elif 100 <= n < 2400 and n % 100 < 60:  # "2030" typed for 20:30
            out.add((n // 100, n % 100))
    for word, hour in _WORD_TIMES.items():
        if re.search(rf"\b{word}\b", text):
            out.add((hour, 0))
    return out


def _time_typed(ctx: ToolContext, value: str) -> bool:
    """Whether the person gave this time: its hour on either clock (3 for 15:00) with the
    same minutes, or noon / midday / midnight. A number that is part of a date ("the 9th",
    "14 Jan") doesn't count."""
    if typed_numbers(ctx) is None:
        return True
    wanted = _parse(value)
    for hour, minute in _clock_times(_said(ctx)):
        if minute == wanted.minute and wanted.hour in {hour, (hour + 12) % 24}:
            return True
    # "in an hour", from when it was typed, rounded as people do
    now = ctx.entered_at
    for ahead in spoken.minutes_from_now(_said(ctx)):
        then = now + timedelta(minutes=ahead)
        gap = abs((then.hour * 60 + then.minute) - (wanted.hour * 60 + wanted.minute))
        if min(gap, 24 * 60 - gap) <= 15:
            return True
    return False


def _minutes_typed(ctx: ToolContext, minutes: int) -> bool:
    if was_typed(ctx, minutes) or was_typed(ctx, minutes / 60):
        return True
    said = _said(ctx).lower()
    if minutes == 30 and re.search(r"\bhalf an? hour\b", said):
        return True
    if minutes == 90 and re.search(r"\ban hour and a half\b", said):
        return True
    # "an hour", but not the one inside "half an hour" (review 5)
    return minutes == 60 and bool(re.search(r"(?<!half )\ban hour\b", said))


def _untyped(ctx: ToolContext, args) -> str | None:
    for name in ("start_time", "end_time"):
        value = getattr(args, name, None)
        if value and not _time_typed(ctx, value):
            return (
                f"{name} {value} is a time the person never gave. Call ask_user for it, "
                'e.g. "What time is it?".'
            )
    minutes = getattr(args, "minutes", None)
    if minutes and not _minutes_typed(ctx, minutes):
        return (
            f"minutes {minutes} is a length the person never gave. Leave minutes out: "
            "the usual length is used."
        )
    return None


NO_CATEGORY = "Uncategorised"  # grey, until brigit or the person sorts it (Ben, 8 Dec)
LEAVE = "Leave uncategorised"
_NONE_WORDS = {w.casefold() for w in (NO_CATEGORY, LEAVE, "No category", "Uncategorized", "None")}
SETTLED = 3  # a category used this often may be picked without asking (Ben, 8 Dec)


def _category(ctx: ToolContext, name: str, title: str) -> tuple[list, ToolResult | None]:
    """The categories to file under (the first is the main one), or a question to ask
    first. Categories are the person's own (Ben, 8 Dec): a new one only comes from a name
    they typed or answered; a known one brigit may pick by itself only once it has been
    used a few times. An event can be in several ("Work, Gigs")."""
    from trackers.calendar import categories

    names = categories.split(name)
    if not names or any(n.casefold() in _NONE_WORDS for n in names):
        return [], None
    # only an answer to brigit's question counts: a word from the entry ("dentist") is
    # not the person choosing a category
    typed = {p.casefold() for a in _answers(ctx) for p in categories.split(a)}
    found = []
    for n in names:
        if n.casefold() in typed or ctx.entry is None:
            found.append(categories.get_or_make(n)[0])
            continue
        known = categories.find(n)
        if known is not None and (
            categories.with_uses().get(pk=known.pk).uses >= SETTLED or _vouched(ctx, known, title)
        ):
            found.append(known)
            continue
        return [], _ask_category(title, known.name if known else n)
    return found, None


def _ask_category(title: str, pick: str = "") -> ToolResult:
    from trackers.calendar import categories

    # brigit's own pick first, so the button is there (review 5)
    top: list[str] = []
    for c in [pick, *(c.name for c in categories.top())]:
        if c and c.casefold() not in {t.casefold() for t in top}:
            top.append(c)
    hint = f" with choices {', '.join(top[:3])}" if top else " with no choices"
    return ToolResult(
        False,
        f'Ask which category it is: call ask_user "Which category is {title}?"{hint}. '
        "Then pass their answer as category exactly as they gave it (several are "
        "fine, separated by commas).",
    )


def _said_none(ctx: ToolContext) -> bool:
    """Whether the person said to leave it without a category. brigit used to pass a blank
    one when it wasn't sure, which counted as their choice and was never asked about
    (Ben's log, 23 Dec: 8 events)."""
    if ctx.entry is None:
        return True
    said = [_entry_text(ctx).casefold(), *(a.strip().casefold() for a in _answers(ctx))]
    return any(word in text for word in _NONE_WORDS - {"none"} for text in said) or (
        "none" in said[1:]
    )


def _vouched(ctx: ToolContext, cat, title: str) -> bool:
    """Whether the person already filed this kind of event under this category: an
    earlier event with the same title is in it, or a note brigit learned from their
    answer names it (Ben, 7 Dec: never ask the same question twice; review 5)."""
    from django.db.models import Q

    same = Event.objects.live().filter(title__iexact=title.strip())
    if same.filter(Q(category=cat) | Q(also=cat)).exists():
        return True
    if ctx.entry is None or not ctx.entry.pk:
        return False
    meanings = ctx.entry.notes_used.filter(tracker__in=("", "calendar")).values_list(
        "meaning", flat=True
    )
    name = re.compile(rf"\b{re.escape(cat.name.casefold())}\b")
    return any(name.search(m.casefold()) for m in meanings)


def _ask_time(title: str, *, adding: bool = True) -> ToolResult:
    times = services.past_times(title)
    hint = f" with choices {', '.join(times)}" if times else " with no choices"
    return ToolResult(
        False,
        f'No time was given. Call ask_user "What time is {title}?"{hint}. '
        f'If they answer "{ALL_DAY}", '
        + (
            "call add_event again with all_day true."
            if adding
            else "leave the event as it is: it is all-day already."
        ),
    )


def _day(ctx: ToolContext, words: str) -> tuple[date | None, ToolResult | None]:
    try:
        return resolve_event_date(words, ctx.today), None
    except AmbiguousDate as exc:
        choices = ", ".join(f"{d:%a %d %b} ({d.isoformat()})" for d in exc.choices)
        return None, ToolResult(
            False,
            f'{exc} Call ask_user "Which {words.split()[-1].title()}?" with choices '
            f"{', '.join(f'{d:%a %d %b}' for d in exc.choices)}, then call again with the "
            f"date as YYYY-MM-DD ({choices}).",
        )
    except ValueError as exc:
        return None, ToolResult(False, str(exc))


def _relative(words: str) -> bool:
    """Whether a date was given as a relative word (Saturday, tomorrow) rather than one
    that names the date (12 Dec, 2026-12-12)."""
    return not _EXPLICIT_DATE.search(words.lower())


def _small_hours(ctx: ToolContext, day: date, words: str, start: time) -> ToolResult | None:
    """ "Flight Saturday 1am": Saturday's 01:00, or the small hours after Saturday night?
    Asked once (Ben, 7 Dec); an answer, or a date that names the day, is taken as given."""
    if start.hour >= SMALL_HOURS_END or not _relative(words) or _answered(ctx):
        return None
    after = day + timedelta(days=1)
    return ToolResult(
        False,
        f'{start:%H:%M} on {words} could be either night. Call ask_user "Is that '
        f'{start:%H:%M} on {day:%a %d %b}, or the night of {day:%a} into {after:%a}?" '
        f"with choices {day:%a %d %b} {start:%H:%M}, {after:%a %d %b} {start:%H:%M}; then "
        f"call again with the date as YYYY-MM-DD ({day.isoformat()} or {after.isoformat()}).",
    )


def _passed_today(ctx: ToolContext, day: date, words: str, start: datetime) -> ToolResult | None:
    """ "Dentist Monday 9am" typed on Monday evening: today has gone, so ask."""
    if words.strip().lower() not in WEEKDAYS or day != ctx.today or start >= ctx.entered_at:
        return None
    if _answered(ctx):
        return None
    later = day + timedelta(days=7)
    return ToolResult(
        False,
        f'{start:%H:%M} today has passed. Call ask_user "Today, or {later:%a %d %b}?" with '
        f"choices Today, {later:%a %d %b}; then call again with the date as YYYY-MM-DD.",
    )


def _span(day: date, start_text: str, end_text: str | None, minutes: int | None, title: str):
    tz = timezone.get_current_timezone()
    start = datetime.combine(day, _parse(start_text), tz)
    if end_text:
        end = datetime.combine(day, _parse(end_text), tz)
        if end <= start:
            end += timedelta(days=1)  # 22:00 to 01:00 runs past midnight
    else:
        end = start + timedelta(minutes=minutes or services.usual_minutes(title))
    return start, end


def _repeat_rule(ctx: ToolContext, args, day: date) -> tuple[str, ToolResult | None]:
    if args.repeat == "none":
        return "", None
    if ctx.entry is not None and not _REPEAT_WORDS.search(_said(ctx)):
        return "", ToolResult(False, "They didn't say it repeats. Add it once, with repeat none.")
    until = None
    if args.repeat_until:
        until, problem = _day(ctx, args.repeat_until)
        if problem:
            return "", problem
    return repeats.rule_for(args.repeat, day, until), None


def _clash_text(e: Event) -> str:
    if e.all_day:  # a day off or a trip doesn't clash with that day's plans (review 5)
        return ""
    found = services.clashes(e.start, e.end, exclude=e.pk)
    if not found:
        return ""
    names = "; ".join(f"{c.title}, {services.when(c)}" for c in found[:3])
    return f" Clashes with {names}."


# -- tools --------------------------------------------------------------------------------


def _add_event(ctx: ToolContext, args: AddEventArgs) -> ToolResult:
    title = args.title.strip()
    if not title:
        return ToolResult(False, "An event needs a title.")
    day, problem = _day(ctx, args.date)
    if problem:
        return problem
    last = day
    if args.end_date:
        last, problem = _day(ctx, args.end_date)
        if problem:
            return problem
        if last < day:
            return ToolResult(False, "end_date is before date.")
    missing = _untyped(ctx, args)
    if missing:
        return ToolResult(False, missing)
    rrule, problem = _repeat_rule(ctx, args, day)
    if problem:
        return problem
    all_day = args.all_day or (args.start_time is None and last > day)
    if all_day:
        if args.start_time is None and last == day and not _chose_all_day(ctx):
            return _ask_time(title)
        start, end = services.midnight(day), services.midnight(last + timedelta(days=1))
    else:
        if args.start_time is None:
            return _ask_time(title)
        start_clock = _parse(args.start_time)
        problem = _small_hours(ctx, day, args.date, start_clock)
        if problem:
            return problem
        start, end = _span(day, args.start_time, args.end_time, args.minutes, title)
        if args.end_date and last > day:
            end = datetime.combine(last, end.time(), start.tzinfo)
        problem = _passed_today(ctx, day, args.date, start)
        if problem:
            return problem
    # saved straight away; with no settled category brigit then asks and sets it
    cats, ask = _category(ctx, args.category, title)
    if not cats and not ask and ctx.job and ctx.job.is_whole and not _said_none(ctx):
        ask = _ask_category(title)  # leaving it out is theirs to choose, not brigit's
    event = Event.objects.create(
        calendar=Calendar.default(),
        user=ctx.entry.user if ctx.entry else None,
        title=title,
        start=start,
        end=end,
        all_day=all_day,
        location=args.location.strip(),
        notes=args.notes.strip(),
        category=cats[0] if cats else None,
        rrule=rrule,
        source_entry=ctx.entry,
    )
    event.also.set(cats[1:])
    if ask:  # this task asks about it: the sweep leaves it alone meanwhile
        Event.objects.filter(pk=event.pk).update(
            category_queued_at=timezone.now(), category_job=ctx.job, category_tries=1
        )
    elif not cats and args.category.strip():  # "Leave uncategorised" said outright
        Event.objects.filter(pk=event.pk).update(category_left=True)
    sync.push_quietly(event)
    return ToolResult(
        True,
        f"Added [id {event.pk}] {services.describe(event)}.{_clash_text(event)}"
        + (f" {_ask_then_set(ask, event)}" if ask else ""),
        {"event_id": event.pk},
    )


def _ask_then_set(ask: ToolResult, event: Event) -> str:
    then = f"call set_event_category with event_id {event.pk} and their answer as category"
    return ask.message.replace("pass their answer as category", then)


def _set_event_category(ctx: ToolContext, args: CategoryArgs) -> ToolResult:
    """Only the category: allowed on other calendars' events too, where it stays in
    Dagda (Ben, 8 Dec: events that come in are sorted by brigit, asking when unsure)."""
    event = Event.objects.live().filter(pk=args.event_id).first()
    if event is None:
        return ToolResult(False, f"No event has id {args.event_id}. Use find_events to get the id.")
    cats, ask = _category(ctx, args.category, event.title)
    if not cats and not ask and not _said_none(ctx):
        ask = _ask_category(event.title)
    if ask:
        return ToolResult(False, _ask_then_set(ask, event))
    keep(ctx, event, label=f"Category changed: {services.describe(event)}")
    # "Leave uncategorised" (or none named) is the person's choice: not asked again
    event.category, event.category_left = (cats[0] if cats else None), not cats
    writable = event.calendar.writable
    event.dirty = event.dirty or writable
    event.save(update_fields=["category", "category_left", "dirty", "updated_at"])
    event.also.set(cats[1:])
    if writable:
        sync.push_quietly(event)
    return ToolResult(
        True,
        f"[id {event.pk}] {event.title} is now {event.category_name}.",
        {"event_id": event.pk},
    )


def _get(event_id: int) -> Event:
    event = Event.objects.live().filter(pk=event_id).first()
    if event is None:
        raise ValueError(f"No event has id {event_id}. Use find_events to get the id.")
    if not event.calendar.writable:
        raise ValueError(f"{event.title} is in {event.calendar.name}, which Dagda can't change.")
    return event


def _set_holiday(ctx: ToolContext, args: HolidayArgs) -> ToolResult:
    first, problem = _day(ctx, args.date)
    if problem:
        return problem
    last = first
    if args.last_date:
        last, problem = _day(ctx, args.last_date)
        if problem:
            return problem
    if last < first:
        return ToolResult(False, f"The last day ({last:%a %d %b}) is before the first.")
    if (last - first).days > 60:
        return ToolResult(False, "That's more than 60 days: check the dates.")
    span = f"{first:%a %d %b}" + (f" to {last:%a %d %b}" if last != first else "")
    weekdays = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    if not any(d.weekday() < 5 for d in weekdays):
        return ToolResult(True, f"{span} is a weekend, and weekends always count as days off.")
    changed = services.set_holidays(first, last, args.off, ctx.entry, ctx.job)
    word = "days off" if args.off else "working days again"
    if not changed:
        return ToolResult(True, f"{span}: already {word}.")
    days_text = ", ".join(f"{d:%a %d %b}" for d in changed)
    return ToolResult(True, f"Marked as {word}: {days_text}.")


def _find_events(ctx: ToolContext, args: FindEventsArgs) -> ToolResult:
    if args.text.strip() and not args.date:
        found = services.search(args.text.strip(), ctx.today)
        label = f'matching "{args.text.strip()}"'
    else:
        first, problem = _day(ctx, args.date or "today")
        if problem:
            return problem
        last = first + timedelta(days=args.days - 1)
        found = services.between(first, last)
        if args.text.strip():
            words = args.text.lower().split()
            found = [e for e in found if all(w in services.describe(e).lower() for w in words)]
        label = f"from {first:%a %d %b} to {last:%a %d %b}"
    if not found:
        return ToolResult(True, f"No events {label}.")
    return ToolResult(
        True,
        f"{len(found)} event{'' if len(found) == 1 else 's'} {label}.",
        {"events": [f"[id {e.pk}] {services.describe(e)}" for e in found]},
    )


def _update_event(ctx: ToolContext, args: UpdateEventArgs) -> ToolResult:
    event = _get(args.event_id)
    missing = _untyped(ctx, args)
    if missing:
        return ToolResult(False, missing)
    keep(ctx, event, label=f"Changed: {services.describe(event)}")
    start_local = timezone.localtime(event.start)
    day = start_local.date()
    if args.date:
        day, problem = _day(ctx, args.date)
        if problem:
            return problem
    all_day = event.all_day if args.all_day is None else args.all_day
    if args.start_time and args.all_day is None:
        all_day = False
    if all_day:
        days = max(1, (event.last_day - event.first_day).days + 1) if event.all_day else 1
        event.start = services.midnight(day)
        event.end = services.midnight(day + timedelta(days=days))
    else:
        if event.all_day and not args.start_time:
            return _ask_time(event.title, adding=False)
        start_text = args.start_time or start_local.strftime("%H:%M")
        if args.start_time and args.date:
            problem = _small_hours(ctx, day, args.date, _parse(args.start_time))
            if problem:
                return problem
        length = args.minutes or (None if event.all_day else event.minutes)
        event.start, event.end = _span(day, start_text, args.end_time, length, event.title)
    event.all_day = all_day
    if args.date and event.rrule:  # a monthly rule keeps to the new date
        event.rrule = repeats.moved_rule(event.rrule, day)
    if args.title is not None and args.title.strip():
        event.title = args.title.strip()
    if args.category is not None:
        cats, problem = _category(ctx, args.category, event.title)
        if problem:
            return problem
        event.category, event.category_left = (cats[0] if cats else None), not cats
        event.also.set(cats[1:])
    for name in ("location", "notes"):
        value = getattr(args, name)
        if value is not None:
            setattr(event, name, value.strip() if isinstance(value, str) else value)
    event.dirty = True
    event.save()
    sync.push_quietly(event)
    series = " Every date in the series moved with it." if event.rrule else ""
    return ToolResult(
        True,
        f"Updated [id {event.pk}] {services.describe(event)}.{series}{_clash_text(event)}",
        {"event_id": event.pk},
    )


def _cancel_event(ctx: ToolContext, args: EventIdArgs) -> ToolResult:
    event = _get(args.event_id)
    event.cancelled_at = timezone.now()
    event.cancelled_by_entry = ctx.entry
    event.dirty = True
    event.save(update_fields=["cancelled_at", "cancelled_by_entry", "dirty", "updated_at"])
    sync.push_quietly(event)
    series = " (the whole series)" if event.rrule else ""
    return ToolResult(True, f"Cancelled {services.describe(event)}{series}", {"event_id": event.pk})


class CalendarTracker(Tracker):
    slug = "calendar"
    name = "Calendar"
    version = "0.12.7"
    icon = "calendar-dots"
    menu_url = "calendar:agenda"
    dashboard_order = 5  # the leftmost card (Ben, 8 Dec)

    def dashboard_widget(self, request, today) -> Widget:
        """The Calendar card (Ben picked C, 8 Dec): the next events as sticky notes with
        their countdowns, as many as fill the window, then this week's gym lamps."""
        from trackers.activity import page as out_page
        from trackers.calendar import page

        now = timezone.localtime()
        week = out_page.week_start(today)
        last = week + timedelta(days=6)
        side = page._side(today, now, week, services.holidays(week, last))
        ahead = [
            e
            for e in services.between(today, today + timedelta(days=60))
            if e.end > now and not e.is_gym
        ]
        # the next ones, where events that clash share one row, laid side by side and
        # lapping each other; they don't count towards the three (Ben, 8 Dec)
        rows: list[list] = []
        for e in ahead:
            if rows and any(e.start < c.end and c.start < e.end for c in rows[-1]):
                rows[-1].append(e)
            elif len(rows) < 10:  # the page shows as many as fill the window (Ben, 8 Dec)
                rows.append([e])
            else:
                break

        def note(e):
            return {
                "e": e,
                "away": page._away(e.first_day, today) if e.first_day > today else "today",
                "tilt": page._tilt(e.pk, e.first_day) // 2,
            }

        return Widget(
            template="calendar/_widget.html",
            url=reverse("calendar:agenda"),
            period="Next up",
            context={"glance": side["glance"], "rows": [[note(e) for e in r] for r in rows]},
        )

    description = (
        "Calendar: appointments and plans at a date and time, usually still to come "
        '("dentist Tuesday 3pm", "dinner at Sam\'s Friday", "gym tomorrow 6pm"), moving '
        'or cancelling them, days off work ("booked Friday off", "holiday 22nd to 24th"), '
        "and questions about what's on. Not things already done: a "
        "workout, walk or meal that happened goes to its own tracker."
    )
    analyse_hint = (
        'one task per event. A plan for later ("dinner at Sam\'s Friday", "gym tomorrow '
        '6pm") is only a calendar task: never also a meal, workout or activity task. Keep '
        'the person\'s date and time words exactly as typed ("next Tuesday", "the 14th"): '
        "never turn them into a date yourself."
    )
    second_look = False  # its tools say exactly what to ask, and only when they need it
    fallback_choice = ALL_DAY
    fallback_rule = ALL_DAY_RULE

    def fallback_for(self, job, question: str = "") -> tuple[str, str]:
        # a category question ends with "Leave uncategorised", not "Make it all-day"
        if job.entry.source == "calendar" or "categor" in question.casefold():
            return LEAVE, f'If the answer is "{LEAVE}", pass category "{NO_CATEGORY}".'
        return self.fallback_choice, self.fallback_rule

    date_words = FUTURE_DATE_WORDS
    guidance = """Calendar rules:
- Pass dates in the person's own words ("tuesday", "next friday", "the 14th"). Never \
work out a date yourself: the tools do that, and tell you when to ask which one.
- Events are found by id: find_events shows each one as [id N]."""
    change_guidance = """- Never guess a time. If add_event says no time was given, call \
ask_user with exactly the question and choices it gives.
- Leave minutes and end_time out unless the person gave a length or an end: the usual \
length is filled in for you.
- category: the person's own categories (listed below with how often each is used). \
Pass one they named, or one listed that it clearly is; if add_event says to ask, ask \
exactly as it says. An event can be in several categories: pass them separated by \
commas, the main one first. set_event_category sets only the category (for events that came \
in from the phone or another calendar). Never make up a new category name yourself: new \
ones come only from the person's words. "Uncategorised" means leave it without one. A \
category question ends with "Leave uncategorised", not "Make it all-day": pass whatever they \
answer as category.
- Put extras in notes ("bring passport"). Put a place in location only if they named one.
- repeat only when they said it repeats ("every Thursday", "fortnightly"). For several \
weekdays ("Mon, Wed and Fri") add one weekly event per day. Changing or cancelling a \
repeating event changes the whole series; to change one date of a series, tell them \
to do it on their phone.
- Days off (a holiday, booked off, annual leave, a bank holiday) go in set_holiday, not \
add_event; for a run of days give date and last_date. "Back at work Thursday" or "not \
off after all" is set_holiday with off false.
- Events marked read-only are from another calendar: you can't change them, except \
their category with set_event_category.
- If a tool result says it clashes with something, say so in your last sentence.
- To move, change or cancel an event, call find_events first, then update_event or \
cancel_event with its id. If two events could be the one they mean, call ask_user \
which, listing both."""
    ask_guidance = """- Use find_events with the day they asked about, or with text to \
find something by name. Give times as they are listed."""

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="add_event",
                description="Put an event in the calendar.",
                args=AddEventArgs,
                handler=_add_event,
            ),
            Tool(
                name="update_event",
                description="Move or change an event: day, times, title, place, notes, category.",
                args=UpdateEventArgs,
                handler=_update_event,
            ),
            Tool(
                name="set_event_category",
                description="Set just an event's category, also on another calendar's events.",
                args=CategoryArgs,
                handler=_set_event_category,
            ),
            Tool(
                name="cancel_event",
                description="Cancel (remove) an event, by id.",
                args=EventIdArgs,
                handler=_cancel_event,
            ),
            Tool(
                name="set_holiday",
                description="Mark days as days off (a holiday, booked off work, annual leave), "
                "or with off false make them working days again. Weekends always count.",
                args=HolidayArgs,
                handler=_set_holiday,
            ),
            Tool(
                name="find_events",
                description="List events with their ids: from a day for a number of days, "
                "or by words in the title or place.",
                args=FindEventsArgs,
                handler=_find_events,
                kind="read",
            ),
        ]

    def context(self, ctx: ToolContext) -> str:
        last = ctx.today + timedelta(days=6)
        coming = services.between(ctx.today, last)[:12]
        off = sorted(d for d in services.holidays(ctx.today, last) if d.weekday() < 5)
        holidays = f"\nHolidays off work: {', '.join(f'{d:%a %d %b}' for d in off)}" if off else ""
        from trackers.calendar import categories

        used = categories.top(12)
        cats = (
            "\nCategories (times used): " + ", ".join(f"{c.name} ({c.uses})" for c in used)
            if used
            else "\nNo categories yet: ask for each one."
        )
        holidays += cats
        if not coming:
            return f"No events in the next 7 days.{holidays}"
        lines = "\n".join(f"[id {e.pk}] {services.describe(e)}" for e in coming)
        return f"Events in the next 7 days:\n{lines}{holidays}"

    def entry_records(self, entry) -> list[EntryRecord]:
        records = []
        for e in Event.objects.filter(source_entry=entry):
            records.append(EntryRecord(services.describe(e), _url(e)))
        for e in Event.objects.filter(cancelled_by_entry=entry):
            records.append(EntryRecord(f"Cancelled: {services.describe(e)}", _url(e)))
        for h in Holiday.objects.filter(source_entry=entry):
            records.append(EntryRecord(f"Day off: {h.day:%a %d %b}", _week(h.day)))
        for h in Holiday.objects.filter(cleared_by_entry=entry):
            records.append(EntryRecord(f"Working day again: {h.day:%a %d %b}", _week(h.day)))
        return records

    def undo_entry(self, entry) -> int:
        return services.undo_entry(entry)

    def claim_records(self, entry, job) -> None:
        services.claim_records(entry, job)

    def undo_job(self, job) -> int:
        return services.undo_job(job)

    def tick(self, now: datetime) -> None:
        """Refresh read-only calendars every half hour, and sync with the CalDAV server
        every CALDAV_SYNC_MINUTES."""
        from django.conf import settings
        from django.core.cache import cache

        if cache.add(FEED_LOCK, now.isoformat(), timeout=feeds.FEED_MINUTES * 60):
            feeds.refresh_all()
        if sync.enabled() and cache.add(
            SYNC_LOCK, now.isoformat(), timeout=settings.CALDAV_SYNC_MINUTES * 60
        ):
            sync.run(now)
        sorting.queue(now)  # brigit sorts out what came in uncategorised (Ben, 8 Dec)

    def alert_types(self) -> list[AlertType]:
        return [
            AlertType(
                key="sync_failing",
                name="Calendar sync failing",
                description="The calendar server couldn't be reached or refused Dagda, so "
                "events aren't reaching your phone.",
                default_on=True,
                params=[AlertParam("minutes", "After", 30, "min", 5, 1440)],
                check=_sync_failing,
            ),
            AlertType(
                key="conflict",
                name="Calendar change lost",
                description="An event was changed here and on your phone at once; the "
                "phone's version was kept.",
                default_on=False,
            ),
        ]


SYNC_LOCK = "calendar-sync-due"
FEED_LOCK = "calendar-feeds-due"


def _sync_failing(now: datetime, params: dict[str, int]) -> list[AlertEvent]:
    home = Calendar.objects.filter(is_default=True).first()
    if home is None or home.failing_since is None:
        return []
    if now - home.failing_since < timedelta(minutes=params.get("minutes", 30)):
        return []
    return [
        AlertEvent(
            f"Calendar sync has failed since {timezone.localtime(home.failing_since):%H:%M}: "
            f"{home.last_error[:120]}",
            url=reverse("settings_section", args=["calendar"]),
            dedupe=f"calsync{home.failing_since.isoformat()}",
            error=True,
        )
    ]


def _week(day: date) -> str:
    return f"{reverse('calendar:agenda')}?week={day.isoformat()}"


def _url(e: Event) -> str:
    return f"{reverse('calendar:agenda')}?week={e.first_day.isoformat()}&event={e.pk}"

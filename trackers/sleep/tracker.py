from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from django.urls import reverse
from django.utils import timezone
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent.amounts import typed_numbers, typed_text
from agent.contract import EntryRecord, HealthType, Tool, ToolContext, ToolResult, Tracker
from agent.dates import resolve_date
from agent.prompts import DATE_WORDS, LEAVE_BLANK, LOG_NOTHING_RULE
from journal.revisions import keep
from trackers.sleep import services
from trackers.sleep.models import Night

CLOCK = "HH:MM, 24-hour (11pm = 23:00)"


def _check_time(value: str | None) -> str | None:
    if value is not None and not re.fullmatch(r"\d{1,2}:\d{2}", value):
        raise ValueError("times must look like 23:30")
    return value


class LogNightArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    woke_time: str = Field(description=f"When they woke: {CLOCK}")
    asleep_time: str | None = Field(default=None, description=f"When they fell asleep: {CLOCK}")
    hours: float | None = Field(
        default=None, gt=0, le=24, description="How long they slept, if given instead"
    )
    date: str = Field(default="today", description=f"The day they woke: {DATE_WORDS}")
    quality: str = Field(default="", description='How it felt, in their words ("rough")')
    notes: str = Field(default="", description="Anything else they said about it")

    @field_validator("woke_time", "asleep_time")
    @classmethod
    def _time(cls, value: str | None) -> str | None:
        return _check_time(value)


class FindNightsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int = Field(default=14, ge=1, le=365, description="Look back this many days")


class NightIdArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    night_id: int = Field(description="The id from find_nights")


class UpdateNightArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    night_id: int = Field(description="The id from find_nights")
    woke_time: str | None = Field(default=None, description=f"New wake time: {CLOCK}")
    asleep_time: str | None = Field(default=None, description=f"New sleep time: {CLOCK}")
    quality: str | None = Field(default=None, description="New quality word")
    notes: str | None = Field(default=None, description="New notes, replacing the old ones")

    @field_validator("woke_time", "asleep_time")
    @classmethod
    def _time(cls, value: str | None) -> str | None:
        return _check_time(value)


def _parse(value: str) -> time:
    hours, minutes = (int(p) for p in value.split(":"))
    if hours > 23 or minutes > 59:
        raise ValueError(f"{value} is not a real time of day.")
    return time(hours, minutes)


def _hours_of(value: str) -> set[int]:
    """A clock time's hour on either clock: 23:00 is 23 or 11."""
    hour = _parse(value).hour
    return {hour, hour % 12, (hour % 12) or 12}


# "Slept midnight till half 9" gives both times (asked three times over, 24 Dec).
_CLOCK_NAMES = {"midnight": 0, "noon": 12, "midday": 12}
_NAMED = re.compile(rf"\b({'|'.join(_CLOCK_NAMES)})\b")
_JUST_WOKE = re.compile(r"\bjust (?:woke|woken|got up|waking|getting up)\b", re.IGNORECASE)


def _just_woke(ctx: ToolContext, value: str) -> bool:
    """ "Just woke up" gives the wake time: when it was typed, give or take half an hour."""
    if ctx.entry is None or not _JUST_WOKE.search(ctx.entry.text):
        return False
    now, woke = ctx.entered_at, _parse(value)
    gap = abs((now.hour * 60 + now.minute) - (woke.hour * 60 + woke.minute))
    return min(gap, 24 * 60 - gap) <= 30


def _untyped(ctx: ToolContext, args) -> str | None:
    """The first time or length the person never gave. Each needs a number of its own:
    in "slept 8 hours" the 8 is the length, so it can't also be an 08:00 wake time
    (review 4). "11.30" or "23:30" reads as one number; its whole part is the hour."""
    numbers = typed_numbers(ctx)
    if numbers is None:
        return None
    pool = [*numbers, *(_CLOCK_NAMES[w] for w in _NAMED.findall(typed_text(ctx) or ""))]

    def take(match) -> bool:
        for i, n in enumerate(pool):
            if match(n):
                del pool[i]
                return True
        return False

    hours = getattr(args, "hours", None)
    if hours is not None and not take(lambda n: abs(n - hours) < 0.05):
        return "hours"
    for name in ("woke_time", "asleep_time"):
        value = getattr(args, name, None)
        if not value:
            continue
        clock = _hours_of(value)
        if name == "woke_time" and _just_woke(ctx, value):
            continue
        # "2030" is 20:30 typed without a colon (Ben, 7 Dec).
        if not take(
            lambda n, clock=clock: int(n) in clock or (100 <= n < 2400 and int(n) // 100 in clock)
        ):
            return name
    return None


def _refuse(name: str) -> ToolResult:
    return ToolResult(
        False,
        f"{name} is a number the person never gave. Call ask_user for it, e.g. "
        '"When did you wake up?" or "When did you fall asleep?".',
    )


def _span(day, woke_text: str, asleep_text: str | None, hours: float | None):
    tz = timezone.get_current_timezone()
    woke = datetime.combine(day, _parse(woke_text), tz)
    if asleep_text:
        asleep = datetime.combine(day, _parse(asleep_text), tz)
        if asleep >= woke:
            asleep -= timedelta(days=1)  # 23:00 is the night before a 07:00 wake
    else:
        asleep = woke - timedelta(hours=hours)
    return asleep, woke


def _woke_on(ctx: ToolContext, args: LogNightArgs) -> date:
    """The calendar date they woke. Typed at 02:00, "today" is still the evening before to
    the rest of Dagda, but "just woke up" is 02:00 on the new date."""
    typed_on = ctx.entered_at.date()
    if args.date.strip() == typed_on.isoformat():
        return typed_on
    day = resolve_date(args.date, ctx.today)
    if day == ctx.today and typed_on > day:
        woke = datetime.combine(typed_on, _parse(args.woke_time), ctx.entered_at.tzinfo)
        if woke <= ctx.entered_at + timedelta(minutes=5):
            return typed_on
    return day


def _log_night(ctx: ToolContext, args: LogNightArgs) -> ToolResult:
    if args.asleep_time is None and args.hours is None:
        return ToolResult(
            False, "A night needs when they fell asleep or how long they slept: call ask_user."
        )
    missing = _untyped(ctx, args)
    if missing:
        return _refuse(missing)
    day = _woke_on(ctx, args)
    asleep, woke = _span(day, args.woke_time, args.asleep_time, args.hours)
    if woke > ctx.now + timedelta(minutes=5):
        return ToolResult(False, "That wake time is still to come. Check the day they woke.")
    night = Night.objects.create(
        user=ctx.entry.user if ctx.entry else None,
        asleep_at=asleep,
        woke_at=woke,
        quality=args.quality.strip(),
        notes=args.notes,
        source_entry=ctx.entry,
    )
    return ToolResult(True, f"Logged {services.describe(night)}", {"night_id": night.pk})


def _get(night_id: int) -> Night:
    night = Night.objects.filter(pk=night_id).first()
    if night is None:
        raise ValueError(f"No night has id {night_id}. Use find_nights to get the id.")
    return night


def _find_nights(ctx: ToolContext, args: FindNightsArgs) -> ToolResult:
    found = services.recent(ctx.today, args.days)
    if not found:
        return ToolResult(True, f"No nights logged in the last {args.days} days.")
    return ToolResult(
        True,
        f"{len(found)} night{'' if len(found) == 1 else 's'}, newest first.",
        {"nights": [f"[id {n.pk}] {services.describe(n)}" for n in found]},
    )


def _update_night(ctx: ToolContext, args: UpdateNightArgs) -> ToolResult:
    night = _get(args.night_id)
    missing = _untyped(ctx, args)
    if missing:
        return _refuse(missing)
    keep(ctx, night, label=f"Changed: {services.describe(night)}")
    woke_local = timezone.localtime(night.woke_at)
    woke_text = args.woke_time or woke_local.strftime("%H:%M")
    asleep_text = args.asleep_time or timezone.localtime(night.asleep_at).strftime("%H:%M")
    night.asleep_at, night.woke_at = _span(woke_local.date(), woke_text, asleep_text, None)
    if args.quality is not None:
        night.quality = args.quality.strip()
    if args.notes is not None:
        night.notes = args.notes
    night.save()
    return ToolResult(True, f"Updated [id {night.pk}] {services.describe(night)}")


def _delete_night(ctx: ToolContext, args: NightIdArgs) -> ToolResult:
    night = _get(args.night_id)
    description = services.describe(night)
    keep(ctx, night, label=f"Deleted: {description}")
    night.delete()
    return ToolResult(True, f"Deleted {description}", {"night_id": args.night_id})


class SleepTracker(Tracker):
    slug = "sleep"
    name = "Sleep"
    version = "0.6.4"
    icon = "moon-stars"
    dashboard_order = 50
    description = (
        "Sleep, naps included: when the person fell asleep and woke up, or how long they "
        "slept, and how the night felt. Not rest during a workout."
    )
    analyse_hint = "one task per night."
    fallback_choice = LEAVE_BLANK
    fallback_rule = LOG_NOTHING_RULE
    guidance = """Nights and naps."""
    change_guidance = """What has to hold:
- The times and the length are theirs. A night needs when they woke, and either when they fell \
asleep or how long they slept. Ask for what is missing: "When did you wake up?", "When did you \
fall asleep?".
- A night belongs to the real date they woke, also before 5am: waking at 3am on the 20th is the \
20th.
How it works:
- "Slept 11 till 7" typed today is asleep_time 23:00, woke_time 07:00, date today.
- "Just woke up" makes woke_time the current time.
- A nap goes in the same way: "napped 2030 to 2330 yesterday" is asleep_time 20:30, woke_time \
23:30, date yesterday. Dagda adds an evening nap to the night after it by itself.
- quality is how it felt, in their words ("rough", "great")."""

    def metrics(self):
        from trackers.sleep.metrics import metrics

        return metrics()

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="log_night",
                description="Record a night's sleep: when they woke, and when they fell asleep "
                "or how long they slept.",
                args=LogNightArgs,
                handler=_log_night,
            ),
            Tool(
                name="update_night",
                description="Change a night's sleep or wake time, quality or notes.",
                args=UpdateNightArgs,
                handler=_update_night,
            ),
            Tool(
                name="delete_night",
                description="Delete a night, by id.",
                args=NightIdArgs,
                handler=_delete_night,
            ),
            Tool(
                name="find_nights",
                description="List recent nights with their ids, newest first.",
                args=FindNightsArgs,
                handler=_find_nights,
                kind="read",
            ),
        ]

    def context(self, ctx: ToolContext) -> str:
        last = services.recent(ctx.today, 3)
        return f"Last night logged: {services.describe(last[0])}" if last else ""

    def entry_records(self, entry) -> list[EntryRecord]:
        url = reverse("body")
        return [
            EntryRecord(services.describe(n), url) for n in Night.objects.filter(source_entry=entry)
        ]

    def undo_entry(self, entry) -> int:
        return services.undo_entry(entry)

    def claim_records(self, entry, job) -> None:
        services.claim_records(entry, job)

    def undo_job(self, job) -> int:
        return services.undo_job(job)

    def health_types(self) -> list[HealthType]:
        return [HealthType("sleep", services.save_health, services.forget_health)]

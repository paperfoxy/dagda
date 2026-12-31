"""The contract every tracker implements.

A tracker is a Django app that registers one `Tracker` instance with the
registry in its `AppConfig.ready()`. Tool arguments are Pydantic models, so the
JSON schema sent to the LLM and the validation of what comes back are the same
code.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from agent.prompts import DATE_WORDS, ESTIMATE, ESTIMATE_RULE

if TYPE_CHECKING:
    from django.http import HttpRequest

    from journal.models import Entry, Job

ToolKind = Literal["write", "read"]


@dataclass
class ToolContext:
    """What a tool handler knows about the request it is serving."""

    now: datetime  # timezone-aware, in the user's time zone
    entry: Entry | None = None
    job: Job | None = None
    tracker: str = ""  # whose tool is running, when one task has several trackers' tools

    @property
    def slug(self) -> str:
        """The tracker this call is for: the running tool's, else the task's own."""
        return self.tracker or (self.job.tracker if self.job is not None else "")

    @property
    def today(self) -> date:
        """The day the entry was typed: the model reads "yesterday" from then, even when
        the task runs later (a question answered after midnight, a re-run). Dagda's day
        may start at 5am, so an entry typed at 01:00 is still the evening before."""
        from dagda import days

        return days.day_of(self.entered_at)

    @property
    def entered_at(self) -> datetime:
        """When the person typed the entry (the job may run later), local time."""
        if self.entry is not None and self.entry.created_at:
            from django.utils import timezone

            return timezone.localtime(self.entry.created_at)
        return self.now


@dataclass
class ToolResult:
    ok: bool
    message: str  # short, for the model and the history page
    data: dict[str, Any] = field(default_factory=dict)

    def for_model(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"ok": self.ok, "message": self.message}
        if self.data:
            payload["data"] = self.data
        return payload


@dataclass
class Tool:
    name: str  # e.g. "log_workout", as the model calls it
    description: str
    args: type[BaseModel]
    handler: Callable[[ToolContext, Any], ToolResult]
    kind: ToolKind = "write"


@dataclass
class Widget:
    """A tracker's card on the dashboard: a template and what it needs."""

    template: str  # e.g. "meals/_widget.html"
    url: str  # where the card's title links to
    period: str = ""  # what the card covers, shown beside the title ("Today")
    context: dict[str, Any] = field(default_factory=dict)  # the template sees it as `w`
    title: str = ""  # the card's heading, when it isn't the tracker's name
    icon: str = ""  # the heading's Phosphor icon, when it isn't the tracker's
    wide: bool = False  # takes two cards' width on wide screens
    inner: dict[str, Widget] = field(default_factory=dict)  # nested cards, by tracker slug


@dataclass
class EntryRecord:
    """Something an entry added, as listed on its history row and page."""

    label: str  # "Breakfast, Fri 4 Dec: 50 g Oats, 200 g Milk"
    url: str = ""


@dataclass
class QuickAction:
    """A fixed action a device can run straight into the tracker, with no LLM
    (POST /api/quick/<tracker>.<name>). The handler gets a ToolContext whose entry is
    the one made for this press, so records point back to it and undo works."""

    name: str  # "log"; devices call it as "meals.log"
    description: str
    args: type[BaseModel]
    handler: Callable[[ToolContext, Any], ToolResult]
    example: dict[str, Any] = field(default_factory=dict)  # shown in Settings


@dataclass
class HealthType:
    """One kind of Health Connect record a tracker saves (POST /api/health, sent by the
    HC Webhook app). `key` is the payload's array name ("steps", "sleep"). `save` gets
    that array and the owner, and returns how many records it added or changed; `forget`
    gets Health Connect ids from the payload's "deleted" list for this key. With `timed`,
    `save` also gets `now=`, when the phone sent the payload (its "timestamp")."""

    key: str
    save: Callable[..., int]
    forget: Callable[[list[str]], int] | None = None
    timed: bool = False


@dataclass
class AlertParam:
    """A number on an alert type that can be changed in Settings (days, minutes...)."""

    key: str
    label: str
    default: int
    unit: str = ""
    min: int = 0
    max: int = 999


@dataclass
class AlertEvent:
    """One thing to tell the person. `dedupe` stops the same event being sent twice
    (a question's id, or a date for a once-a-day check)."""

    text: str
    url: str = ""
    dedupe: str = ""
    error: bool = False
    in_bell: bool = True  # False when the bell already shows it (a question): push only


@dataclass
class Attention:
    """Something that needs doing ("Out of milk"), for the Needs doing list. Each tracker
    adds its own from Phase 8 on; Phase 13's board sorts them into Today, This week and
    Can wait (`when`)."""

    TODAY = "today"
    WEEK = "week"
    LATER = "later"

    text: str
    url: str = ""
    when: str = WEEK
    key: str = ""  # stable id, for done and snooze on the board later


@dataclass
class Metric:
    """Something a tracker can measure, so goals (Phase 9) and later analysis can read it
    without knowing the tracker. `values(first, last)` gives the value for each Dagda day
    from first to last inclusive (days with nothing left out); a "week" metric gives one
    value per week, keyed by its Monday, for the weeks those days touch.

    `default` and `direction` are the goal Dagda starts with when none was set; a metric
    with no default (weight) has no goal until one is set."""

    DAY = "day"
    WEEK = "week"
    AT_LEAST = "at_least"
    AT_MOST = "at_most"

    key: str  # "protein"; unique across trackers
    label: str  # "Protein"
    unit: str  # "g"
    values: Callable[[date, date], dict[date, float]]
    period: str = DAY
    direction: str = AT_LEAST
    default: float | None = None
    step: float = 1  # how finely the target is set (sleep: 0.25 h)
    # A day with no value: True counts it as 0 (no water logged = none drunk), False
    # leaves it unjudged (sleep only logged when remembered, meals not logged that day).
    blank_is_zero: bool = False
    # False: a rest day doesn't excuse it, so the day is still judged (Ben: rest days
    # shouldn't affect the sleep goal (15 Dec) or water (23 Dec)).
    rest_days: bool = True


@dataclass
class AlertType:
    """Something a tracker can alert about. Each one is on or off in Settings, with its
    params adjustable; quiet hours and the daily cap apply to all of them.

    `check`, if given, is run by the worker every few minutes with the current time and
    the type's param values, and returns events to send. Types without a check are sent
    from the code that notices the event (alerts.notify)."""

    key: str  # "no_workout"; stored as "exercise.no_workout"
    name: str
    description: str
    default_on: bool = True
    params: list[AlertParam] = field(default_factory=list)
    check: Callable[[datetime, dict[str, int]], list[AlertEvent]] | None = None


class Tracker(ABC):
    slug: str = ""  # "exercise"
    name: str = ""  # "Exercise"
    version: str = "0.1.0"  # this tracker's own version; see README "Version"
    always_on: bool = False  # enabled whatever DAGDA_TRACKERS says (goals: every page needs it)
    description: str = ""  # one line the analyse step uses to route
    guidance: str = ""  # what it is for and how it shows things: sent to every task
    change_guidance: str = ""  # what has to hold and how it works, for "change" tasks
    ask_guidance: str = ""  # extra rules only for "ask" tasks (read tools only)
    analyse_hint: str = ""  # how the analyse step should split work for this tracker
    # Words (a regex, matched whole) that always bring this tracker in when one brigit
    # handles the whole message (agent.whole), whatever it picks itself.
    words: str = ""
    # The last button on every question this tracker's tasks ask, and the rule that
    # tells brigit what it means. Gym swaps in LEAVE_BLANK: it never guesses.
    fallback_choice: str = ESTIMATE
    fallback_rule: str = ESTIMATE_RULE

    def fallback_for(self, job, question: str = "") -> tuple[str, str]:
        """The last button and its rule for this task (or this question): fallback_choice
        and fallback_rule unless a tracker has its own (Calendar's category questions)."""
        return self.fallback_choice, self.fallback_rule

    # Whether brigit checks its own question before it goes out (runner._second_look).
    # Off where the tools themselves say what to ask.
    second_look: bool = True

    # The date words this tracker's tools take, as the task's rules describe them.
    # Calendar looks forward, so it swaps in its own.
    date_words: str = DATE_WORDS
    menu_url: str = ""  # URL name of its main page, listed in the Dagda menu ("meals:today")
    icon: str = "squares-four"  # Phosphor icon name (phosphoricons.com) for menus and cards
    dashboard_order: int = 100  # lower comes first (leftmost) among the dashboard cards
    # Another tracker's slug: when that one is enabled, this card sits inside its card
    # (its widget arrives in that widget's `inner`) instead of standing alone.
    dashboard_inside: str = ""
    # Whether notes brigit learns for this tracker may hold amounts ("my usual bowl" =
    # 350 g). Off by default: Gym never keeps weights or reps (agent.notes).
    note_amounts: bool = False

    def guidance_for(self, mode: str) -> str:
        return "\n".join(p for p in (self.guidance.strip(), self.notes_for(mode)) if p)

    def notes_for(self, mode: str) -> str:
        """The part of the guidance for this kind of task only."""
        return (self.ask_guidance if mode == "ask" else self.change_guidance).strip()

    @abstractmethod
    def tools(self) -> list[Tool]: ...

    def context(self, ctx: ToolContext) -> str:
        """Short, current facts for the model (known names, today's totals...)."""
        return ""

    def overlooked(self, text: str, entry: Entry) -> str:
        """Something in a message that this tracker would expect to have by now, said to
        brigit when it checks its work ("" for nothing)."""
        return ""

    def dashboard_widget(self, request: HttpRequest, today: date) -> Widget | None:
        """This tracker's card on the dashboard, or None for no card."""
        return None

    def entry_records(self, entry: Entry) -> list[EntryRecord]:
        """What this entry added to the tracker, for the history page."""
        return []

    def undo_entry(self, entry: Entry) -> int:
        """Remove what this entry added. Returns how many records were removed."""
        return 0

    def claim_records(self, entry: Entry, job: Job) -> None:
        """Mark the records this entry added that no task has claimed yet as added by
        this task. Called after each tool call that worked."""
        return None

    def undo_job(self, job: Job) -> int:
        """Remove what one task added (a stopped task). Returns how many records went."""
        return 0

    def quick_actions(self) -> list[QuickAction]:
        """Actions devices can run with no LLM (the device API)."""
        return []

    def attention(self, today: date) -> list[Attention]:
        """What needs doing now, from this tracker (running low, use soon...)."""
        return []

    def metrics(self) -> list[Metric]:
        """What this tracker can measure, for goals and analysis."""
        return []

    def alert_types(self) -> list[AlertType]:
        """Alerts this tracker can send (Settings → Alerts)."""
        return []

    def health_types(self) -> list[HealthType]:
        """Health Connect records this tracker takes from the phone (POST /api/health)."""
        return []

    def tick(self, now: datetime) -> None:
        """Background upkeep, run every few minutes on the worker's alerts thread."""
        return None

    def learn(self, phrase: str, meaning: str) -> str | None:
        """A chance to keep what brigit learned in the tracker's own data instead of a
        note (water: a container's size). Returns what was saved, or None for a note."""
        return None

    def answer_local(self, clarification, text: str) -> str:
        """Handle the answer to a question this tracker asked itself (its
        tool_call_id starts "local:<slug>:"), without brigit. Returns the task result."""
        raise NotImplementedError

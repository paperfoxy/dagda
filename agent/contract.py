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

    @property
    def today(self) -> date:
        """The day the entry was typed: the model reads "yesterday" from then, even when
        the task runs later (a question answered after midnight, a re-run)."""
        return self.entered_at.date()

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
    name: str  # e.g. "log_workout"; the registry exposes it as "exercise__log_workout"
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


@dataclass
class EntryRecord:
    """Something an entry added, as listed on its history row and page."""

    label: str  # "Breakfast, Fri 4 Dec: 50 g Oats, 200 g Milk"
    url: str = ""


class Tracker(ABC):
    slug: str = ""  # "exercise"
    name: str = ""  # "Exercise"
    version: str = "0.1.0"  # this tracker's own version; see README "Version"
    description: str = ""  # one line the analyse step uses to route
    guidance: str = ""  # rules sent to every task of this tracker
    change_guidance: str = ""  # extra rules only for "change" tasks (they have write tools)
    ask_guidance: str = ""  # extra rules only for "ask" tasks (read tools only)
    analyse_hint: str = ""  # how the analyse step should split work for this tracker
    menu_url: str = ""  # URL name of its main page, listed in the Dagda menu ("meals:today")
    icon: str = "squares-four"  # Phosphor icon name (phosphoricons.com) for menus and cards
    dashboard_order: int = 100  # lower comes first (leftmost) among the dashboard cards

    def guidance_for(self, mode: str) -> str:
        extra = self.ask_guidance if mode == "ask" else self.change_guidance
        return "\n".join(part.strip() for part in (self.guidance, extra) if part.strip())

    @abstractmethod
    def tools(self) -> list[Tool]: ...

    def context(self, ctx: ToolContext) -> str:
        """Short, current facts for the model (known names, today's totals...)."""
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

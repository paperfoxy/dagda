"""The chat: your messages, brigit's replies and questions, and your answers, as one
conversation in the order they were said (Ben, 27 Dec).

It is built from the entries, not from Conversation.messages: those hold what brigit was
sent (rules, tool calls, facts), start over when it condenses, and are empty with
LLM_CONVERSATION off. The entries go back to the first one either way."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from django.utils import timezone

from agent.registry import registry
from dagda import days
from journal import queue
from journal.models import Clarification, Entry, Job, Upkeep

SHOWN = 25  # entries at a time
SAID = (Entry.Source.WEB, Entry.Source.API)


@dataclass
class Line:
    """One thing said. `kind`: you, answer, reply, question, busy, failed or upkeep."""

    kind: str
    at: datetime
    entry: Entry | None = None
    text: str = ""
    records: list = field(default_factory=list)
    question: Clarification | None = None
    upkeep: Upkeep | None = None
    about: str = ""  # what it belongs to, when something else was said in between
    new_day: object = None

    @property
    def mine(self) -> bool:
        return self.kind in ("you", "answer")


def _lines_of(entry: Entry) -> list[Line]:
    lines = [Line("you", entry.created_at, entry, entry.text)]
    jobs = list(entry.jobs.all())
    tasks = [j for j in jobs if j.kind == Job.Kind.TASK]
    for job in jobs:
        for q in job.clarifications.all():
            lines.append(Line("question", q.created_at, entry, q.question, question=q))
            if q.status == Clarification.Status.ANSWERED:
                lines.append(Line("answer", q.answered_at, entry, q.answer))
    status = entry.status
    ended = max((j.finished_at for j in jobs if j.finished_at), default=None)
    if status in ("undone", "cancelled"):
        at = entry.undone_at or entry.cancelled_at
        lines.append(Line("upkeep", at, entry, "You undid this" if entry.undone_at else "Stopped"))
    elif entry.is_active:
        lines.append(Line("busy", timezone.now(), entry))
    elif status in ("failed", "partial", "done") and ended:
        said = " ".join(j.result.strip() for j in tasks if j.result.strip())
        failed = " ".join(j.error.strip() for j in jobs if j.status == Job.Status.FAILED)
        records = queue.entry_records(entry)
        if said or records:
            lines.append(Line("reply", ended, entry, said, records))
        if failed:
            lines.append(Line("failed", ended, entry, failed))
    return lines


def lines(shown: int = SHOWN) -> tuple[list[Line], bool]:
    """The last `shown` messages with everything said about them, oldest first, and
    whether there is more before that."""
    found = list(
        Entry.objects.filter(source__in=SAID).prefetch_related("jobs__clarifications")[: shown + 1]
    )
    more, found = len(found) > shown, found[:shown]
    said = [line for entry in found for line in _lines_of(entry)]
    if found:
        since = min(e.created_at for e in found)
        said += [
            Line("upkeep", w.started_at, text=w.title, upkeep=w)
            for w in Upkeep.objects.filter(kind=Upkeep.Kind.CONDENSE, started_at__gte=since)
        ]
    said.sort(key=lambda line: line.at)
    before = None
    for line in said:
        if before is None or days.day_of(before.at) != days.day_of(line.at):
            line.new_day = days.day_of(line.at)
        if line.entry and line.kind != "you" and (before is None or before.entry != line.entry):
            line.about = line.entry.text
        before = line
    return said, more


def context(shown: int = SHOWN) -> dict:
    said, more = lines(shown)
    return {"chat_lines": said, "chat_more": more}


__all__ = ["context", "lines", "registry"]

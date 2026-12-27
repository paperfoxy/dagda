"""The chat above the log bar: your messages, what brigit said and asked, and your answers,
in the order they were said (Ben, 27 Dec).

It is built from the entries, not from Conversation.messages. Those hold what brigit was
sent (rules, tool calls, facts), start again when it condenses, and are empty with
LLM_CONVERSATION off. The entries go back to the first one either way."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from django.utils import timezone

from dagda import days
from journal import queue
from journal.models import Clarification, Entry, Job, Upkeep

SHOWN = 25  # messages at a time
MOST = 500
# What you typed yourself. The watch's and the calendar's questions stay in the bell.
TYPED = (Entry.Source.WEB, Entry.Source.API, Entry.Source.RECEIPT)


@dataclass
class Line:
    """One line of it. `kind`: you, answer, reply, question, failed, busy, waiting, or note
    for what happened to the conversation itself."""

    kind: str
    at: datetime
    text: str = ""
    entry: Entry | None = None
    records: list = field(default_factory=list)
    question: Clarification | None = None
    icon: str = ""
    about: str = ""  # the message it belongs to, when something else came in between
    new_day: date | None = None

    @property
    def mine(self) -> bool:
        return self.kind in ("you", "answer")


def _questions(entry: Entry, jobs: list[Job]) -> list[Line]:
    lines = []
    for q in (q for job in jobs for q in job.clarifications.all()):
        lines.append(Line("question", q.created_at, q.question, entry, question=q))
        if q.status == Clarification.Status.ANSWERED:
            lines.append(Line("answer", q.answered_at or q.created_at, q.answer, entry))
    return lines


def _outcome(entry: Entry, jobs: list[Job], now: datetime) -> list[Line]:
    """What came of a message: brigit's reply with what it saved, or where it is up to."""
    status = entry.status
    if status == "queued":
        return [Line("waiting", now, "In line.", entry)]
    if entry.is_active:
        return [Line("busy", now, "", entry)]
    if status == "needs_input":
        return []
    ended = max((j.finished_at for j in jobs if j.finished_at), default=entry.created_at)
    said = "\n".join(j.result.strip() for j in jobs if j.kind == Job.Kind.TASK and j.result.strip())
    records = queue.entry_records(entry)
    errors = [j.error.strip() or "It failed." for j in jobs if j.status == Job.Status.FAILED]
    lines = []
    if said or records:
        lines.append(Line("reply", ended, said, entry, records))
    elif status == "done":
        lines.append(Line("reply", ended, "Nothing was added.", entry))
    if errors:
        lines.append(Line("failed", ended, "\n".join(errors), entry))
    if status == "undone":
        lines.append(Line("note", entry.undone_at, "Undone", entry, icon="arrow-counter-clockwise"))
    if status == "cancelled":
        lines.append(Line("note", entry.cancelled_at, "Cancelled", entry, icon="x-circle"))
    return lines


def _upkeep(since: datetime | None, now: datetime) -> list[Line]:
    """Where brigit summed the conversation up, and anything it is doing on its own now."""
    lines = []
    if since:
        condensed = Upkeep.objects.filter(
            kind=Upkeep.Kind.CONDENSE, state=Upkeep.State.DONE, started_at__gte=since
        )
        lines = [Line("note", w.started_at, w.title, icon=w.icon) for w in condensed]
    if running := Upkeep.objects.filter(state=Upkeep.State.RUNNING).first():
        lines.append(Line("busy", now, running.title))
    return lines


def lines(shown: int = SHOWN, now: datetime | None = None) -> tuple[list[Line], bool]:
    """The last `shown` messages and everything said about them, oldest first, and whether
    there are earlier ones."""
    now = now or timezone.now()
    typed = Entry.objects.filter(source__in=TYPED).prefetch_related("jobs__clarifications")
    found = list(typed[: shown + 1])
    more, found = len(found) > shown, found[:shown]
    said = []
    for entry in reversed(found):
        jobs = list(entry.jobs.all())
        said.append(Line("you", entry.created_at, entry.text, entry))
        said += _questions(entry, jobs) + _outcome(entry, jobs, now)
    said += _upkeep(found[-1].created_at if found else None, now)
    said.sort(key=lambda line: line.at)
    before = None
    for line in said:
        day = days.day_of(line.at)
        if before is None or days.day_of(before.at) != day:
            line.new_day = day
        if line.entry and line.kind != "you" and (before is None or before.entry != line.entry):
            line.about = line.entry.text
        before = line
    return said, more


def context(shown: int = SHOWN) -> dict:
    shown = max(SHOWN, min(shown, MOST))
    said, more = lines(shown)
    return {"lines": said, "earlier": shown + SHOWN if more and shown < MOST else None}

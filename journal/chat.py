"""The chat above the log bar: your messages, what brigit said and asked, and your answers,
in the order they were said (Ben, 27 Dec).

It is built from the entries, not from Conversation.messages. Those hold what brigit was
sent (rules, tool calls, facts), start again when it condenses, and are empty with
LLM_CONVERSATION off. The entries go back to the first one either way."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

from django.core.cache import caches
from django.db.models import Exists, OuterRef, Q
from django.urls import reverse
from django.utils import timezone

from agent import conversation, whole
from agent.registry import registry
from dagda import days
from journal import queue
from journal.models import Clarification, Entry, Job, Rule, Upkeep

SHOWN = 25  # messages at a time
MOST = 250  # further back is History's
RECORDS_KEPT = 300  # seconds
REACH = 150  # how far back the waiting key fetches; older ones open on their own page
# What you typed yourself. The text of the others is a label Dagda wrote.
TYPED = (Entry.Source.WEB, Entry.Source.API, Entry.Source.RECEIPT)


@dataclass
class Line:
    """One line of it. `kind`: you, answer, reply, question, rule, failed, busy, waiting,
    or note for what happened to the conversation itself."""

    kind: str
    at: datetime
    text: str = ""
    entry: Entry | None = None
    records: list = field(default_factory=list)
    question: Clarification | None = None
    rule: Rule | None = None
    icon: str = ""
    about: str = ""  # the message it belongs to, when something else came in between
    new_day: date | None = None

    @property
    def mine(self) -> bool:
        return self.kind in ("you", "answer")

    @property
    def open(self) -> bool:
        """Waits for an answer."""
        if self.question:
            return self.question.status == Clarification.Status.OPEN
        return self.rule is not None and self.rule.state == Rule.State.SUGGESTED

    @property
    def key(self) -> str:
        """The same line in the next fetch, so the page can stay where you were reading."""
        if self.rule:
            return f"{self.kind}-{self.rule.card}"
        about = self.question or self.entry
        return f"{self.kind}-{about.pk if about else self.at.timestamp()}"


def _entries():
    """Every entry with something to show, newest first: what you typed, whatever asked you
    something (the watch's workouts, the calendar's events) and anything in the works."""
    asked = Clarification.objects.filter(job__entry=OuterRef("pk"))
    in_hand = Job.objects.filter(entry=OuterRef("pk"), status__in=queue.IN_QUEUE)
    return Entry.objects.filter(Q(source__in=TYPED) | Exists(asked) | Exists(in_hand)).order_by(
        "-created_at", "-id"
    )


def _questions(entry: Entry, jobs: list[Job]) -> list[Line]:
    lines = []
    for q in (q for job in jobs for q in job.clarifications.all()):
        lines.append(Line("question", q.created_at, q.question, entry, question=q))
        if q.status == Clarification.Status.ANSWERED:
            lines.append(Line("answer", q.answered_at or q.created_at, q.answer, entry, question=q))
    return lines


def _doing(jobs: list[Job]) -> str:
    """The step brigit is on."""
    names = []
    for job in (j for j in jobs if j.status == Job.Status.RUNNING):
        if job.kind == Job.Kind.ANALYSE:
            return "Reading it"
        info = registry.get(job.tracker) if job.tracker else None
        name = whole.names(job.trackers) if job.is_whole else info.name if info else job.tracker
        if name:
            names.append(name)
    return f"Working on {', '.join(names)}" if names else ""


def _records(entry: Entry, status: str, fresh: bool, saved: dict[int, set[str]]) -> list:
    """What it saved. Further back than the latest messages the answer is kept for a few
    minutes: the chat is fetched again every few seconds while brigit works."""
    if fresh:
        return queue.entry_records(entry, saved)
    memory = caches["memory"]
    key = f"chat-records-{entry.pk}-{status}"
    kept = memory.get(key)
    if kept is None:
        found = queue.entry_records(entry, saved)
        kept = [(tracker.slug, records) for tracker, records in found]
        memory.set(key, kept, RECORDS_KEPT)
    return [(registry.get(slug), records) for slug, records in kept]


def _outcome(
    entry: Entry, jobs: list[Job], now: datetime, fresh: bool, saved: dict[int, set[str]]
) -> list[Line]:
    """What came of a message: brigit's reply with what it saved, or where it is up to."""
    status = entry.status
    if status == "queued":
        return [Line("waiting", now, "In line.", entry)]
    if entry.is_active:
        return [Line("busy", now, _doing(jobs), entry)]
    if status == "needs_input":
        return []
    ended = max((j.finished_at for j in jobs if j.finished_at), default=entry.created_at)
    said = "\n".join(j.result.strip() for j in jobs if j.kind == Job.Kind.TASK and j.result.strip())
    records = _records(entry, status, fresh, saved)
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


def _rules(since: datetime | None) -> list[Line]:
    """The rules brigit suggested, and what you said to each."""
    suggested = Rule.objects.filter(source=Rule.Source.BRIGIT).select_related("entry")
    if since:
        suggested = suggested.filter(created_at__gte=since)
    lines = []
    for rule in suggested:
        lines.append(Line("rule", rule.created_at, rule.text, rule.entry, rule=rule))
        if rule.state != Rule.State.SUGGESTED and rule.decided_at:
            said = "Yes, do that" if rule.state == Rule.State.ON else "No thanks"
            lines.append(Line("answer", rule.decided_at, said, rule.entry, rule=rule))
    return lines


def lines(shown: int = SHOWN, now: datetime | None = None) -> tuple[list[Line], bool]:
    """The last `shown` messages and everything said about them, oldest first, and whether
    there are earlier ones."""
    now = now or timezone.now()
    found = list(_entries().prefetch_related("jobs__clarifications")[: shown + 1])
    more, found = len(found) > shown, found[:shown]
    said = []
    latest = {e.pk for e in found[:SHOWN]}
    saved = queue.saved_in(found)
    for entry in reversed(found):
        jobs = list(entry.jobs.all())
        if entry.source in TYPED:
            said.append(Line("you", entry.created_at, entry.text, entry))
        said += _questions(entry, jobs)
        said += _outcome(entry, jobs, now, entry.pk in latest, saved)
    said += _upkeep(found[-1].created_at if found else None, now)
    said += _rules(found[-1].created_at if more else None)
    said.sort(key=lambda line: line.at)
    before = None
    for line in said:
        day = days.day_of(line.at)
        if before is None or days.day_of(before.at) != day:
            line.new_day = day
        new_subject = line.entry and (before is None or before.entry != line.entry)
        # A question Dagda asked itself says what it is about (its entry's text is the question).
        told = line.kind == "you" or (line.kind == "question" and line.entry.source not in TYPED)
        if new_subject and not told:
            line.about = line.entry.text
        before = line
    return said, more


def _waiting() -> dict:
    """What the waiting key needs: how many wait, how many messages back the oldest is, and
    the page of the oldest one too far back to fetch."""
    asked = list(queue.open_questions().order_by("job__entry__created_at"))
    suggested = list(Rule.objects.filter(state=Rule.State.SUGGESTED).order_by("created_at"))
    if not asked and not suggested:
        return {"waiting": 0}
    back = list(_entries().values_list("pk", "created_at")[: REACH + 1])
    whole_chat = len(back) <= REACH
    place = {pk: n for n, (pk, _) in enumerate(back[:REACH], 1)}
    reach, far = 0, ""
    for q in asked:
        if n := place.get(q.job.entry_id):
            reach = max(reach, n)
        else:
            far = far or q.job.entry.get_absolute_url()
    for rule in suggested:
        n = next((n for n, (_, at) in enumerate(back[:REACH], 1) if at <= rule.created_at), None)
        if n or whole_chat:
            reach = max(reach, n or len(back))
        else:
            far = far or reverse("rule_edit", args=[rule.pk])
    return {"waiting": len(asked) + len(suggested), "reach": reach, "far": far}


def context(shown: int = SHOWN) -> dict:
    shown = max(SHOWN, min(shown, MOST))
    said, more = lines(shown)
    return {
        "lines": said,
        "shown": shown,
        "earlier": min(shown + SHOWN, MOST) if more and shown < MOST else None,
        "older": more and shown >= MOST,
        "context": conversation.meter(12),
        **_waiting(),
    }

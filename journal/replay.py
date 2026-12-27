"""Run old entries through brigit again and see what it does now (Ben, 23 Dec: the entries
where brigit got it wrong are the test for one brigit per message).

Everything happens on a throwaway SQLite copy of the database, with the calendar server
and phone alerts switched off, so nothing real changes. For each entry the copy is wound
back to when it was typed: later entries' records, foods and notes are taken out. When
brigit asks something, it gets the answer the person gave the first time.

`manage.py replay` drives this.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import timedelta
from unittest import mock

from django.db.models import ProtectedError
from django.utils import timezone

from agent import conversation, whole
from agent.llm import LLMClient, LLMUnavailable
from agent.prompts import ESTIMATE
from dagda import days
from journal import queue
from journal.models import Clarification, Conversation, Entry, Job, LLMCallLog, Memory, Note, Rule
from journal.worker import process_one

logger = logging.getLogger(__name__)

MAX_JOBS = 40  # per entry, so a confused model can't run for ever

# Ben's log, 7 to 23 Dec 2026: the 32 entries brigit handled badly, then 7 it got right
# that must stay right. Numbers only: what they say stays in Ben's own database.
BADLY = (3, 5, 6, 9, 12, 13, 15, 29, 31, 69, 73, 77, 79, 85, 91, 94, 95, 97)
BADLY += (101, 103, 104, 106, 108, 112, 114, 119, 120, 121, 122, 126, 129, 134)
WELL = (34, 36, 81, 111, 115, 117, 133)
TEST_SET = tuple(sorted(BADLY + WELL))


@dataclass
class Outcome:
    status: str = ""
    saved: list[str] = field(default_factory=list)
    questions: list[tuple[str, str]] = field(default_factory=list)  # (question, answer)
    result: str = ""
    seconds: float = 0
    calls: int = 0
    trackers: str = ""
    refused: list[str] = field(default_factory=list)  # what was sent and what came back
    did: list[str] = field(default_factory=list)  # changes that aren't records (a recipe)
    steps: list[str] = field(default_factory=list)  # what each call cost (call_line)


def call_line(log: LLMCallLog) -> str:
    """Where one call's time went. brigit reads slowly, but only what it hasn't just read:
    llama.cpp's "timings" say how much was new and how much it still remembered."""
    raw = log.response or {}
    timings = raw.get("timings") or {}
    details = (raw.get("usage") or {}).get("prompt_tokens_details") or {}
    kept = timings.get("cache_n", details.get("cached_tokens"))
    new = timings.get("prompt_n")
    if new is None and log.prompt_tokens is not None:
        new = log.prompt_tokens - (kept or 0)
    wrote = timings.get("predicted_n", log.completion_tokens)

    def took(key: str) -> str:
        return f" in {timings[key] / 1000:.0f} s" if key in timings else ""

    parts = [f"{log.duration_ms / 1000:.0f} s"]
    if new is not None:
        parts.append(f"read {new} new tokens{took('prompt_ms')}")
    if kept is not None:
        parts.append(f"remembered {kept}")
    if wrote is not None:
        parts.append(f"wrote {wrote}{took('predicted_ms')}")
    if log.error:
        parts.append("failed")
    did = [c["function"]["name"] for c in log.tool_calls or []]
    line = f"{', '.join(did) or 'reply'}: {', '.join(parts)}"
    said = " ".join((log.content or "").split())
    return f"{line}. Said: {said[:300]}" if said else line


def outcome(entry: Entry, answers: bool = True) -> Outcome:
    """What an entry came to, from its records and jobs."""
    entry = Entry.objects.get(pk=entry.pk)
    jobs = list(entry.jobs.prefetch_related("llm_calls", "clarifications", "tool_calls"))
    calls = [c for j in jobs for c in j.llm_calls.all()]
    return Outcome(
        status=entry.status_label,
        saved=whole.saved_lines(entry),
        questions=[(q.question, q.answer) for j in jobs for q in j.clarifications.all()],
        result=" ".join(j.error or j.result for j in jobs if j.kind == "task"),
        seconds=sum(c.duration_ms for c in calls) / 1000,
        calls=len(calls),
        trackers=whole.names(
            dict.fromkeys(s for j in jobs if j.kind == "task" for s in (j.trackers or [j.tracker]))
        ),
        steps=[call_line(c) for c in calls],
        refused=[
            f"{t.tool}: {t.message[:300]} Sent: {json.dumps(t.arguments, ensure_ascii=False)}"
            for j in jobs
            for t in j.tool_calls.all()
            if not t.ok
        ],
        did=[
            t.message
            for j in jobs
            for t in j.tool_calls.all()
            if t.ok and t.tool in ("save_recipe", "save_food", "suggest_rule")
        ],
    )


def wind_back(entry: Entry) -> None:
    """Take the entry's own records and everything after it out (on the copy), newest
    first, as undoing them one by one would, and queue the entry to be read again."""
    from trackers.meals.models import Food, Meal

    later = Entry.objects.filter(created_at__gt=entry.created_at).order_by("-created_at", "-id")
    for old in later:
        queue._remove_records(old)
    later.delete()
    # meals put right by hand afterwards aren't what brigit saw either
    Meal.objects.filter(created_at__gt=entry.created_at, items__source_entry=None).delete()
    queue.rerun(entry)
    # anything else still waiting for brigit is not part of this
    Job.objects.filter(status__in=queue.IN_QUEUE).exclude(entry=entry).update(
        status=Job.Status.SKIPPED
    )
    Note.objects.filter(created_at__gte=entry.created_at).delete()
    Rule.objects.filter(created_at__gte=entry.created_at).delete()
    for food in Food.objects.filter(created_at__gte=entry.created_at):
        try:
            food.delete()
        except ProtectedError:  # a meal added by hand still uses it
            continue


def _their_answer(question: str, real: list[tuple[str, str]], *, alone: bool) -> str:
    """What they said the first time that fits this question ("" if nothing does). A lone
    question gets all of it: brigit now asks at once what it once asked bit by bit. With
    several prompts, each gets the answers to the questions most like it, so "150 g" of
    rice isn't the answer to "which day?" (entry 134)."""
    if alone:
        return ". ".join(a for _, a in real)
    words = _topic(question)
    return ". ".join(a for q, a in real if _topic(q) & words)


_ASKING = set("how much many what which when where who you your did do does have had".split())
_ASKING |= set("was were is are it this that the a an of in on at for to or and roughly".split())


def _topic(question: str) -> set[str]:
    return set(re.findall(r"[^\W\d_]{3,}", question.casefold())) - _ASKING


def run(entry: Entry, client: LLMClient) -> Outcome:
    """Read one entry again from the start, answering its questions as they were
    answered the first time (then with "Use your best estimate")."""
    real = answers_given(entry)
    wind_back(entry)
    return work(entry, real, client)


def answers_given(entry: Entry) -> list[tuple[str, str]]:
    """What the person answered to each question the first time, estimates aside."""
    given = list(
        Clarification.objects.filter(job__entry=entry, status=Clarification.Status.ANSWERED)
        .order_by("id")
        .values_list("question", "answer")
    )
    return [(q, a) for q, a in given if a.casefold() != ESTIMATE.casefold()]


def work(entry: Entry, real: list[tuple[str, str]], client: LLMClient) -> Outcome:
    """Everything brigit does for one queued entry, its questions answered on the way."""
    started = time.monotonic()
    asked = 0
    for _job in range(MAX_JOBS):
        waiting = list(queue.open_questions().filter(job__entry=entry))
        for question in waiting:
            fallback = (question.choices or [ESTIMATE])[-1]
            said = _their_answer(question.question, real, alone=len(waiting) == 1)
            queue.answer(question, said if asked == 0 and said else fallback)
        asked += bool(waiting)
        if not process_one(client, "replay"):
            # brigit dropped out: try again now rather than wait for the usual delay
            waiting = entry.jobs.filter(status=Job.Status.QUEUED, available_at__isnull=False)
            if not waiting.update(available_at=None):
                break
    done = outcome(entry)
    done.seconds = done.seconds or time.monotonic() - started
    return done


class Clock:
    """Dagda's idea of now, set back to when each message was typed and running on from
    there, so "today" and what brigit is told about it are that day's."""

    def __init__(self) -> None:
        self.real = timezone.now
        self.shift = timedelta(0)

    def now(self):
        return self.real() + self.shift

    def set(self, moment) -> None:
        self.shift = moment - self.real()


def typed_between(first: int, last: int) -> list[Entry]:
    """The messages typed in a stretch, oldest first."""
    typed = Entry.objects.filter(
        pk__gte=first,
        pk__lte=last,
        source__in=(Entry.Source.WEB, Entry.Source.API),
        cancelled_at__isnull=True,
    )
    return list(typed.order_by("created_at", "id"))


def _pause(clock: Clock, until, client: LLMClient) -> list[str]:
    """What the worker does before the next message, typed at `until`: condense the
    conversation if it is full, or the next morning if a day more might not fit."""
    now = clock.now()
    morning = days.bounds(days.day_of(now))[1] + timedelta(minutes=30)
    wake = morning if morning < until else now + timedelta(minutes=15)
    if wake >= until:
        return []
    clock.set(wake)
    before = conversation.current()
    started = time.monotonic()
    conversation.idle(client)
    if conversation.current() == before:
        return []
    known = conversation.memory()
    took = (time.monotonic() - started) / 60
    return [
        f"## Condensed {timezone.localtime(wake):%a %d %b %H:%M}, {took:.0f} min",
        "",
        f"The new conversation starts at about {conversation.size(conversation.current())} tokens.",
        "",
        *(f"> {line}" for line in (known.text if known else "No notes.").splitlines()),
        "",
    ]


def talk(entries: list[Entry], client: LLMClient, write, progress=lambda text: None) -> list:
    """Read a stretch of messages again, in order, as one running conversation (agent.
    conversation). Unlike `run`, each one builds on what brigit made of those before it.
    Returns the outcomes for `totals`."""
    first = entries[0]
    old = [(entry, outcome(entry), answers_given(entry)) for entry in entries]
    clock, rows = Clock(), []
    wind_back(first)
    Entry.objects.filter(pk=first.pk).delete()
    Conversation.objects.all().delete()
    Memory.objects.filter(created_at__gte=first.created_at).delete()
    with mock.patch("django.utils.timezone.now", clock.now):
        for n, (entry, before, real) in enumerate(old, 1):
            if rows:
                for line in _pause(clock, entry.created_at, client):
                    write(line)
            clock.set(entry.created_at)
            progress(f"{n} of {len(old)}: entry {entry.pk}...")
            again = Entry.objects.create(
                pk=entry.pk, text=entry.text, source=entry.source, user_id=entry.user_id
            )
            Job.objects.create(entry=again, kind=Job.Kind.ANALYSE, status=Job.Status.QUEUED)
            try:
                result = work(again, real, client)
            except Exception as exc:  # written down, so it can't end an overnight run
                logger.exception("Entry %s crashed", entry.pk)
                result = Outcome(status="the test itself crashed", result=f"{exc}")
            rows.append([("At the time", before), ("One conversation", result)])
            write(entry_lines(entry, rows[-1]))
            if conv := conversation.current():
                day = conversation.average_day(clock.now())
                write(
                    f"The conversation is at about {conversation.size(conv)} tokens. An average "
                    f"day adds about {day}.\n"
                )
    return rows


def check_brigit(client: LLMClient) -> str:
    """Why brigit can't be used ("" if it can), before an hours-long run starts."""
    try:
        client.chat([{"role": "user", "content": "Reply with the word ready."}], [], thinking=False)
    except LLMUnavailable as exc:
        return str(exc)
    return ""


def _outcome_lines(name: str, o: Outcome) -> list[str]:
    minutes, seconds = divmod(round(o.seconds), 60)
    lines = [f"**{name}**: {o.status}, {o.calls} brigit calls, {minutes} min {seconds:02d} s", ""]
    lines += [f"- Saved in {line}" for line in o.saved] or ["- No records"]
    lines += [f"- {' '.join(line.split())[:300]}" for line in o.did]
    for question, answer in o.questions:
        lines.append(f"- Asked: {' '.join(question.split())}")
        lines.append(f"  - Answered: {' '.join(answer.split()) or '(nothing)'}")
    if o.result:
        lines.append(f"- Said: {' '.join(o.result.split())[:600]}")
    if o.trackers:
        lines.append(f"- Trackers: {o.trackers}")
    lines += [f"- Refused: {' '.join(line.split())[:900]}" for line in o.refused]
    if o.steps:
        lines.append("- brigit's calls:")
        lines += [f"  {n}. {step}" for n, step in enumerate(o.steps, 1)]
    return [*lines, ""]


def entry_lines(entry: Entry, results: list[tuple[str, Outcome]]) -> str:
    when = timezone.localtime(entry.created_at)
    lines = [f"## Entry {entry.pk}, {when:%a %d %b %H:%M}", ""]
    lines += [f"> {line}" for line in entry.text.strip().splitlines()]
    lines.append("")
    for name, result in results:
        lines += _outcome_lines(name, result)
    return "\n".join(lines) + "\n"


def totals(rows: list[list[tuple[str, Outcome]]]) -> str:
    """One line per version: questions, entries that saved nothing, and time."""
    names = [name for name, _ in rows[0]] if rows else []
    lines = ["## Totals", ""]
    for n, name in enumerate(names):
        got = [row[n][1] for row in rows]
        lines.append(
            f"- **{name}**: {sum(len(o.questions) for o in got)} questions, "
            f"{sum(not (o.saved or o.did) for o in got)} entries saved nothing, "
            f"{sum(o.seconds for o in got) / 60:.0f} min of brigit's time"
        )
    return "\n".join(lines) + "\n"

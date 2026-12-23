"""brigit's log as one readable file (Ben, 23 Dec), to look through real entries and see
why one was logged wrong: what was typed, how it was split, every tool call, question
and answer, and what was saved. Entries that look wrong are flagged and counted first.

Settings → What brigit knows → Download, or `manage.py export_log`.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta

from django.conf import settings
from django.utils import timezone

from agent.registry import registry
from dagda import __version__
from journal import queue
from journal.models import Clarification, Entry, Job

MAX_DAYS = 365
DEFAULT_DAYS = 14
ASK_USER = "ask_user"
REMEMBER = "remember"

# Entries brigit never reads: a device's fixed action and a finished shop.
NOT_READ = (Entry.Source.QUICK, Entry.Source.SHOP)


def clean_days(value, default: int = DEFAULT_DAYS) -> int:
    """A number of days from a form or URL, kept to 1..MAX_DAYS."""
    try:
        return min(max(int(value), 1), MAX_DAYS)
    except (TypeError, ValueError):
        return default


def entries(days: int, now: datetime | None = None) -> list[Entry]:
    since = (now or timezone.now()) - timedelta(days=days)
    return list(
        Entry.objects.filter(created_at__gte=since)
        .exclude(source__in=NOT_READ)
        .order_by("created_at", "id")
        .prefetch_related(
            "jobs__tool_calls", "jobs__clarifications", "jobs__llm_calls", "notes_used"
        )
    )


def _saved(job: Job) -> bool:
    """Whether a tool that writes worked. A tool that no longer exists counts as a
    write, so an old entry is never flagged by mistake."""
    tracker = next((t for t in registry.all() if t.slug == job.tracker), None)
    reads = {t.name for t in tracker.tools() if t.kind == "read"} if tracker else set()
    return any(c.ok and c.tool not in reads | {ASK_USER, REMEMBER} for c in job.tool_calls.all())


def flags(entry: Entry) -> list[str]:
    """Why this entry is worth a look, in a few words each. Empty when it looks fine."""
    out = []
    jobs = list(entry.jobs.all())
    if entry.cancelled_at is not None:
        out.append("cancelled")
    elif entry.undone_at is not None:
        out.append("undone")
    if any(j.status in (Job.Status.FAILED, Job.Status.SKIPPED) for j in jobs):
        out.append("a task failed")
    for job in jobs:
        questions = list(job.clarifications.all())
        if any(q.status == Clarification.Status.DISMISSED for q in questions):
            out.append("question dismissed")
        elif (
            job.kind == Job.Kind.TASK
            and job.mode == Job.Mode.CHANGE
            and job.status == Job.Status.DONE
            and not any(q.tool_call_id.startswith(queue.LOCAL) for q in questions)
            and not _saved(job)
        ):
            out.append("finished with nothing saved")
        if questions:
            out.append("asked a question")
        if any(not c.ok for c in job.tool_calls.all()):
            out.append("a tool refused")
    if jobs and not any(j.kind == Job.Kind.TASK for j in jobs):
        if all(j.status == Job.Status.DONE for j in jobs):
            out.append("no tasks")
    return list(dict.fromkeys(out))


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in (text or "").strip().splitlines()) or "> (empty)"


def _one_line(text: str) -> str:
    return " ".join((text or "").split())


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def _given(job: Job) -> str:
    """What a task was told, without the fixed rules (they are in the code)."""
    return next((m.get("content") or "" for m in job.messages if m.get("role") == "user"), "")


def _job_lines(job: Job) -> list[str]:
    calls = list(job.llm_calls.all())
    took = f", {len(calls)} brigit calls, {sum(c.duration_ms for c in calls) / 1000:.0f} s"
    timing = took if calls else ""
    if job.kind == Job.Kind.ANALYSE:
        lines = [f"### Splitting [{job.status}{timing}]", ""]
    else:
        name = f"Task {job.plan_ref or job.pk}: {job.tracker}, {job.mode}"
        lines = [f"### {name} [{job.status}{timing}]", "", _quote(job.instruction), ""]
    for question in job.clarifications.all():
        lines.append(f"- Question: {_one_line(question.question)}")
        if question.choices:
            lines.append(f"  - Buttons: {_json(question.choices)}")
        answer = _one_line(question.answer) or f"({question.status})"
        lines.append(f"  - Answer: {answer}")
    for tool in job.tool_calls.all():
        lines.append(f"- {'ok' if tool.ok else 'REFUSED'} {tool.tool} {_json(tool.arguments)}")
        lines.append(f"  - {_one_line(tool.message)}")
    for call in calls:
        if call.error:
            lines.append(f"- brigit call failed: {_one_line(call.error)}")
        if call.content.strip():
            lines.append(f"- brigit said: {_one_line(call.content)}")
        if call.reasoning.strip():
            lines.append(f"- brigit thought: {_one_line(call.reasoning)}")
    if job.result:
        lines.append(f"- Result: {_one_line(job.result)}")
    if job.error:
        lines.append(f"- Error: {_one_line(job.error)}")
    if job.kind == Job.Kind.TASK and (given := _given(job)):
        lines += ["", "What the task was given:", "", _quote(given)]
    return [*lines, ""]


def _entry_lines(entry: Entry, found: list[str]) -> list[str]:
    when = timezone.localtime(entry.created_at)
    lines = [
        f"## Entry {entry.pk}, {when:%a %d %b %Y %H:%M}, {entry.status_label}",
        "",
        _quote(entry.text),
        "",
        f"- From: {entry.get_source_display()}",
    ]
    if found:
        lines.append(f"- Look at: {', '.join(found)}")
    for note in entry.notes_used.all():
        lines.append(f"- Note used: “{note.phrase}” means {note.meaning}")
    for tracker, records in queue.entry_records(entry):
        lines += [f"- Saved in {tracker.name}: {_one_line(r.label)}" for r in records]
    lines.append("")
    for job in entry.jobs.all():
        lines += _job_lines(job)
    return lines


def build(days: int, *, only_flagged: bool = False, now: datetime | None = None) -> str:
    """The log as Markdown, oldest entry first."""
    now = now or timezone.now()
    found = [(entry, flags(entry)) for entry in entries(days, now)]
    counts = Counter(flag for _, fl in found for flag in fl)
    shown = [(e, fl) for e, fl in found if fl or not only_flagged]
    lines = [
        "# brigit's log",
        "",
        f"- Made: {timezone.localtime(now):%a %d %b %Y %H:%M}, Dagda {__version__}",
        f"- Covers: the last {days} day{'s' if days != 1 else ''}, {len(found)} entries"
        + (f", {len(shown)} of them shown (only those worth a look)" if only_flagged else ""),
        f"- Trackers on: {', '.join(t.slug for t in registry.enabled())}",
        f"- Thinking: splitting {'on' if settings.LLM_THINKING_ANALYSE else 'off'}, "
        f"tasks {'on' if settings.LLM_THINKING_TASKS else 'off'}",
    ]
    lines += [f"- Entries with “{flag}”: {n}" for flag, n in counts.most_common()]
    lines.append("")
    for entry, fl in shown:
        lines += _entry_lines(entry, fl)
    return "\n".join(lines).rstrip() + "\n"

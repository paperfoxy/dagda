"""The bell drawer's Entries tab: what Dagda is working on now, and what it finished
lately. Built for every page (context_processors.site) and for the bell's poll."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from agent import whole
from agent.registry import registry
from journal import queue
from journal.models import Entry, Job, Rule, Upkeep

DONE_SHOWN = 12
DONE_WINDOW = timedelta(hours=24)

# How a job reads on its lamp, by status.
JOB_WORDS = {
    "queued": "waiting",
    "running": "working",
    "blocked": "after the others",
    "needs_input": "asks you",
    "done": "done",
    "failed": "failed",
    "skipped": "skipped",
    "cancelled": "stopped",
}
ENTRY_WORDS = {
    "queued": "in line",
    "analysing": "reading",
    "processing": "working",
    "needs_input": "asks you",
    "done": "done",
    "partial": "part done",
    "failed": "failed",
    "cancelled": "stopped",
    "undone": "undone",
}


def questions() -> dict:
    """What waits for an answer: tasks' questions, and the rules brigit suggests."""
    asked = list(queue.open_questions())
    suggested = list(Rule.objects.filter(state=Rule.State.SUGGESTED).select_related("entry"))
    return {"questions": asked, "rules": suggested, "waiting": len(asked) + len(suggested)}


def _dress(entry: Entry) -> Entry:
    entry.st = entry.status
    entry.word = ENTRY_WORDS.get(entry.st, entry.st)
    entry.lamps = []
    for job in entry.jobs.all():
        if job.kind == Job.Kind.ANALYSE:
            icon, name = "brain", "Read"
        else:
            info = registry.get(job.tracker) if job.tracker else None
            icon = info.icon if info else "squares-four"
            name = info.name if info else (job.tracker or "Task").title()
            if job.is_whole:
                name = whole.names(job.trackers) or "brigit"
        job.icon, job.name, job.word = icon, name, JOB_WORDS.get(job.status, job.status)
        entry.lamps.append(job)
    return entry


def entries_tab(now=None) -> dict:
    now = now or timezone.now()
    working = list(
        Entry.objects.filter(jobs__status__in=queue.IN_QUEUE)
        .distinct()
        .prefetch_related("jobs")
        .order_by("created_at", "id")
    )
    working_ids = {e.pk for e in working}
    finished = [
        e
        for e in Entry.objects.filter(created_at__gte=now - DONE_WINDOW)
        .prefetch_related("jobs")
        .order_by("-created_at", "-id")[: DONE_SHOWN + len(working_ids)]
        if e.pk not in working_ids
    ][:DONE_SHOWN]
    for entry in working:
        _dress(entry)
    for entry in finished:
        _dress(entry)
        entry.records = queue.entry_records(entry)
        entry.n = sum(len(items) for _, items in entry.records)
    upkeep = Upkeep.objects.filter(state=Upkeep.State.RUNNING).first()
    # Changes whenever an entry joins, a step moves on or one finishes: the bell's poll
    # swaps the tab in only then.
    sig = ";".join(
        f"{e.pk}:{e.st}:"
        + ",".join(f"{j.pk}{j.status[0]}{'c' if j.cancelled_at else ''}" for j in e.lamps)
        for e in working + finished
    )
    if upkeep:
        sig = f"u{upkeep.pk};{sig}"
    return {
        "entries_sig": sig,
        "entries_working": working,
        "upkeep": upkeep,  # what brigit is doing on its own, if anything
        "entries_finished": finished,
        "entries_busy": bool(upkeep)
        or any(j.status in queue.WORKING for e in working for j in e.lamps),
        # The header's processing screen runs only while brigit is actually at work.
        "entries_running": bool(upkeep)
        or any(j.status == Job.Status.RUNNING for e in working for j in e.lamps),
    }

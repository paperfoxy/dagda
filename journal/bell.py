"""What the header keeps up with on every page: the questions waiting for an answer (the
bell's number, answered in the chat) and whether brigit is at work. Built for every page
(context_processors.site) and for the bell's poll."""

from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from journal import queue
from journal.models import Entry, Job, Rule, Upkeep

DONE_WATCHED = 12
DONE_WINDOW = timedelta(hours=24)


def waiting() -> list[int]:
    """What waits for an answer: tasks' questions, then the rules brigit suggests
    (Rule.card, below zero)."""
    asked = list(queue.open_questions().values_list("pk", flat=True))
    return asked + [r.card for r in Rule.objects.filter(state=Rule.State.SUGGESTED)]


def work(now=None) -> dict:
    """What Dagda is doing. `work_sig` changes whenever an entry joins, a step moves on or
    one finishes, so the page knows when to fetch the chat and the dashboard again."""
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
        .order_by("-created_at", "-id")[: DONE_WATCHED + len(working_ids)]
        if e.pk not in working_ids
    ][:DONE_WATCHED]
    upkeep = Upkeep.objects.filter(state=Upkeep.State.RUNNING).first()
    sig = ";".join(
        f"{e.pk}:{e.status}:"
        + ",".join(f"{j.pk}{j.status[0]}{'c' if j.cancelled_at else ''}" for j in e.jobs.all())
        for e in working + finished
    )
    if upkeep:
        sig = f"u{upkeep.pk};{sig}"
    steps = [j.status for e in working for j in e.jobs.all()]
    return {
        "work_sig": sig,
        "work_busy": bool(upkeep) or any(s in queue.WORKING for s in steps),
        # The header's processing screen runs only while brigit is actually at work.
        "work_running": bool(upkeep) or Job.Status.RUNNING in steps,
    }

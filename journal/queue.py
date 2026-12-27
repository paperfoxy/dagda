"""The job queue: creating, claiming and finishing jobs.

Claiming is a single conditional UPDATE, so several workers can run at once
without taking the same job. A running job holds a lease (`locked_until`);
if its worker dies, the lease expires and the job goes back to the queue.
"""

from __future__ import annotations

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Greatest
from django.utils import timezone

from agent.prompts import FALLBACKS, REMEMBER_HINT, SKIPPED_QUESTION
from journal.models import Clarification, Entry, Job

# Longer than one LLM call can take (LLM_TIMEOUT_S, 5 minutes), so a slow call never
# looks like a dead worker. The lease is renewed before each call.
LEASE = timedelta(minutes=10)
BACKOFF = [timedelta(seconds=30), timedelta(minutes=2), timedelta(minutes=10)]


# What the worker writes when a job ends. Never the whole row: the person may have pressed
# Stop a moment earlier, and a full save would wipe that job's cancelled_at.
FINISH_FIELDS = ["status", "error", "locked_until", "finished_at", "updated_at"]


def enqueue_entry(text: str, *, source: str = Entry.Source.WEB, user=None, device=None) -> Entry:
    if source in (Entry.Source.WEB, Entry.Source.API):
        from trackers.stock import receipts

        # A pasted receipt skips the analyse step: Python reads its lines (Phase 8.3).
        if receipts.looks_like_receipt(text):
            return receipts.take(text, user=user).entry
    with transaction.atomic():
        entry = Entry.objects.create(text=text, source=source, user=user, device=device)
        Job.objects.create(entry=entry, kind=Job.Kind.ANALYSE, status=Job.Status.QUEUED)
    return entry


def ready_jobs(now=None):
    now = now or timezone.now()
    return Job.objects.filter(status=Job.Status.QUEUED, entry__cancelled_at__isnull=True).filter(
        Q(available_at__isnull=True) | Q(available_at__lte=now)
    )


def lease() -> timedelta:
    from agent.llm import CONVERSATION_TIMEOUT_S

    if settings.LLM_CONVERSATION:
        return timedelta(seconds=CONVERSATION_TIMEOUT_S) + LEASE
    return LEASE


def claim_next(worker: str, now=None) -> Job | None:
    now = now or timezone.now()
    for job_id in ready_jobs(now).order_by("id").values_list("id", flat=True)[:10]:
        claimed = Job.objects.filter(id=job_id, status=Job.Status.QUEUED).update(
            status=Job.Status.RUNNING,
            worker=worker,
            locked_until=now + lease(),
            attempts=F("attempts") + 1,
            started_at=now,
            updated_at=now,
        )
        if claimed:
            return Job.objects.get(id=job_id)
    return None


def heartbeat(job: Job, now=None) -> None:
    now = now or timezone.now()
    job.locked_until = now + lease()
    Job.objects.filter(id=job.id, status=Job.Status.RUNNING).update(locked_until=job.locked_until)


def complete(job: Job, result: str, now=None) -> None:
    now = now or timezone.now()
    with transaction.atomic():
        job.status = Job.Status.DONE
        job.result = result
        job.error = ""
        job.locked_until = None
        job.finished_at = now
        job.save(update_fields=[*FINISH_FIELDS, "result"])
        _unblock_dependents(job)


def fail(job: Job, error: str, now=None) -> None:
    now = now or timezone.now()
    with transaction.atomic():
        job.status = Job.Status.FAILED
        job.error = error
        job.locked_until = None
        job.finished_at = now
        job.save(update_fields=FINISH_FIELDS)
        _skip_dependents(job, now)
        # Ben: a failed task also lands in the bell's drawer; nothing else changes.
        # Phase 5: it is the "A task failed" alert type, so it can also go to ntfy.
        from agent.contract import AlertEvent
        from alerts.service import notify

        what = f"{job.tracker.title()} task" if job.tracker else "Reading your entry"
        if job.is_whole:
            what = "Logging your entry"
        notify(
            "dagda.task_failed",
            AlertEvent(
                f"{what} failed: “{job.entry.text[:60]}”",
                url=job.entry.get_absolute_url(),
                error=True,
            ),
        )


def wait_for_answer(job: Job, now=None) -> None:
    """Pause a task until the person answers its question. Dependents stay blocked."""
    now = now or timezone.now()
    job.status = Job.Status.NEEDS_INPUT
    job.locked_until = None
    job.save(update_fields=["status", "locked_until", "updated_at"])


# Clarification.tool_call_id of a question a tracker asked itself: "local:<slug>:...".
LOCAL = "local:"


def _answer_local(clarification: Clarification, text: str) -> str:
    from agent.registry import registry

    slug = clarification.tool_call_id.split(":")[1]
    tracker = registry.get(slug)
    if tracker is None:
        return f"Tracker {slug!r} is not enabled."
    return tracker.answer_local(clarification, text)


def answer(clarification: Clarification, text: str, now=None) -> None:
    """Record the person's answer. Once every question asked with it is settled, the task
    goes back in the queue and carries on from the saved conversation."""
    now = now or timezone.now()
    text = text.strip()
    if not text:
        raise ValueError("The answer is empty.")
    with transaction.atomic():
        # the job first: two answers sent together must not both think the other is open
        job = Job.objects.select_for_update().get(pk=clarification.job_id)
        clarification = Clarification.objects.select_for_update().get(pk=clarification.pk)
        if clarification.status != Clarification.Status.OPEN:
            raise ValueError("This question was already answered or dismissed.")
        clarification.status = Clarification.Status.ANSWERED
        clarification.answer = text
        clarification.answered_at = now
        clarification.save()
        if clarification.tool_call_id.startswith(LOCAL):
            # A question Dagda asked itself (no brigit conversation): the tracker
            # handles the answer at once.
            complete(job, _answer_local(clarification, text), now)
            return
        if job.kind == Job.Kind.ANALYSE:
            # "What did you mean?": the entry is read again with the answer added
            # (agent.runner.entry_text), so nothing goes on the old conversation.
            job.messages = []
            _carry_on(job)
        elif not _asked_with(clarification).filter(status=Clarification.Status.OPEN).exists():
            _take_answers(job, clarification)


def _asked_with(clarification: Clarification):
    """The questions from the same ask_user call, itself included. brigit can open several
    prompts at once, e.g. one per food."""
    return Clarification.objects.filter(
        job_id=clarification.job_id, tool_call_id=clarification.tool_call_id
    ).order_by("id")


def _carry_on(job: Job) -> None:
    job.status = Job.Status.QUEUED
    job.attempts = 0  # attempts count LLM outages, not questions
    job.available_at = None
    job.save()


def _take_answers(job: Job, clarification: Clarification) -> None:
    """Give brigit the answers as the ask_user call's result, and carry on."""
    import json

    questions = list(_asked_with(clarification))
    if len(questions) == 1 and not job.conversation_id:
        message = f"The person answered: {questions[0].answer}"
    else:
        message = "The person answered:" + "".join(
            f"\n- {q.question} {q.answer or SKIPPED_QUESTION}" for q in questions
        )
    reply = {"ok": True, "message": message}
    # Something to learn from: brigit gets the remember tool (agent.runner).
    fallbacks = {"", *(f.casefold() for f in FALLBACKS)}
    if job.mode == Job.Mode.CHANGE and any(q.answer.casefold() not in fallbacks for q in questions):
        reply["note"] = REMEMBER_HINT
    if job.conversation_id:
        from agent.conversation import answer_turn

        job.messages = [
            answer_turn(job, "\n\n".join(str(v) for k, v in reply.items() if k != "ok"))
        ]
        _carry_on(job)
        return
    job.messages = [
        *job.messages,
        {
            "role": "tool",
            "tool_call_id": clarification.tool_call_id,
            "content": json.dumps(reply, ensure_ascii=False),
        },
    ]
    _carry_on(job)


def dismiss(clarification: Clarification, now=None) -> None:
    """Close a question without an answer: the task finishes with whatever it
    had already recorded, and anything waiting for it carries on. If other questions were
    asked with it, only this one is skipped."""
    now = now or timezone.now()
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=clarification.job_id)
        clarification = Clarification.objects.select_for_update().get(pk=clarification.pk)
        if clarification.status != Clarification.Status.OPEN:
            raise ValueError("This question was already answered or dismissed.")
        clarification.status = Clarification.Status.DISMISSED
        clarification.answered_at = now
        clarification.save()
        together = _asked_with(clarification)
        if together.filter(status=Clarification.Status.OPEN).exists():
            return
        if together.filter(status=Clarification.Status.ANSWERED).exists():
            _take_answers(job, clarification)
            return
        not_records = ("ask_user", "remember", "suggest_rule", "open_tracker")
        done = list(job.tool_calls.filter(ok=True).exclude(tool__in=not_records))
        result = "; ".join(c.message for c in done) or "Nothing recorded."
        complete(job, f"Question dismissed. {result}", now)


# Jobs still in the queue, in the order they joined it. A finished job (done,
# failed or skipped) leaves. One waiting on a dependency or an answer stays.
IN_QUEUE = (Job.Status.QUEUED, Job.Status.RUNNING, Job.Status.BLOCKED, Job.Status.NEEDS_INPUT)
WORKING = (Job.Status.QUEUED, Job.Status.RUNNING)


def open_questions():
    return Clarification.objects.filter(status=Clarification.Status.OPEN).select_related(
        "job__entry"
    )


def retry_later(job: Job, error: str, now=None) -> None:
    """Put a job back after a temporary problem, or fail it once out of attempts."""
    now = now or timezone.now()
    if job.attempts >= job.max_attempts:
        fail(job, f"Gave up after {job.attempts} attempts. Last error: {error}", now)
        return
    delay = BACKOFF[min(job.attempts, len(BACKOFF)) - 1] if job.attempts else BACKOFF[0]
    job.status = Job.Status.QUEUED
    job.error = error
    job.locked_until = None
    job.available_at = now + delay
    job.save(update_fields=["status", "error", "locked_until", "available_at", "updated_at"])


def put_back(job: Job) -> None:
    """Return a job to the queue because the worker is stopping, not because anything
    went wrong: the claim's attempt is given back, and a task carries on from its saved
    conversation."""
    Job.objects.filter(pk=job.pk, status=Job.Status.RUNNING).update(
        status=Job.Status.QUEUED,
        worker="",
        locked_until=None,
        available_at=None,
        attempts=Greatest(F("attempts") - 1, 0),
        updated_at=timezone.now(),
    )


def release_orphans(worker: str, now=None) -> int:
    """At start-up: jobs still marked running by an earlier worker on this machine whose
    process is gone (killed before it could put them back) return to the queue now,
    instead of waiting out their 10-minute lease."""
    host, _, _pid = worker.rpartition(":")
    count = 0
    for job in Job.objects.filter(status=Job.Status.RUNNING, worker__startswith=f"{host}:"):
        if job.worker == worker or _process_alive(job.worker.rpartition(":")[2]):
            continue
        if job.cancelled_at is not None or job.entry.cancelled_at is not None:
            stop_cancelled(job, now)
        else:
            put_back(job)
        count += 1
    return count


def _process_alive(pid: str) -> bool:
    import os

    if not pid.isdigit():
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # alive, but someone else's
        return True
    return True


def release_stale(now=None) -> int:
    """Return jobs whose worker vanished to the queue (or fail them if out of attempts)."""
    now = now or timezone.now()
    count = 0
    for job in Job.objects.filter(status=Job.Status.RUNNING, locked_until__lt=now):
        if job.cancelled_at is not None or job.entry.cancelled_at is not None:
            stop_cancelled(job, now)
            count += 1
            continue
        retry_later(job, "The worker stopped while running this job.", now)
        count += 1
    return count


def _unblock_dependents(job: Job) -> None:
    for dependent in job.dependents.filter(status=Job.Status.BLOCKED):
        if not dependent.depends_on.exclude(status=Job.Status.DONE).exists():
            dependent.status = Job.Status.QUEUED
            dependent.save(update_fields=["status", "updated_at"])


def _skip_dependents(job: Job, now) -> None:
    for dependent in job.dependents.filter(status__in=[Job.Status.BLOCKED, Job.Status.QUEUED]):
        dependent.status = Job.Status.SKIPPED
        dependent.error = f"Skipped because task #{job.plan_ref or job.id} failed."
        dependent.finished_at = now
        dependent.save()
        _skip_dependents(dependent, now)


def prune_llm_logs(now=None) -> int:
    """Delete LLM call logs older than LLM_LOG_DAYS (0 keeps them forever)."""
    from datetime import timedelta

    from journal.models import Conversation, LLMCallLog

    days = settings.LLM_LOG_DAYS
    if days <= 0:
        return 0
    cutoff = (now or timezone.now()) - timedelta(days=days)
    # a question still open in an old conversation needs it when the answer comes
    open_jobs = Job.objects.filter(status=Job.Status.NEEDS_INPUT, conversation__isnull=False)
    old = Conversation.objects.filter(ended_at__lt=cutoff)
    old.exclude(pk__in=open_jobs.values("conversation_id")).delete()
    deleted, _ = LLMCallLog.objects.filter(created_at__lt=cutoff).delete()
    return deleted


UNFINISHED = (Job.Status.QUEUED, Job.Status.BLOCKED, Job.Status.NEEDS_INPUT)
BUSY = "Dagda is working on this entry right now. Try again when it has finished."


def saved_in(entries: list[Entry]) -> dict[int, set[str]]:
    """Which apps hold something pointing at each entry, in one query per kind of record.
    Give it to entry_records when showing many entries, so only those trackers are asked."""
    from django.apps import apps

    from journal.models import Revision

    ids = [e.pk for e in entries]
    found: dict[int, set[str]] = {pk: set() for pk in ids}
    for model in apps.get_models():
        if model._meta.app_label == "journal" and model is not Revision:
            continue  # its jobs and questions are not records
        for field in model._meta.concrete_fields:
            if field.related_model is Entry:
                rows = model._base_manager.filter(**{f"{field.name}__in": ids})
                for pk in rows.order_by().values_list(field.attname, flat=True).distinct():
                    found[pk].add(model._meta.app_label)
    return found


def _app_of(tracker) -> str | None:
    from django.apps import apps

    app = apps.get_containing_app_config(type(tracker).__module__)
    return app.label if app else None


def entry_records(entry: Entry, saved: dict[int, set[str]] | None = None):
    """What the entry added, per tracker: [(tracker, [EntryRecord, ...]), ...]. `saved` is
    saved_in() of the entries being shown."""
    from agent.contract import EntryRecord
    from agent.registry import registry
    from journal import revisions

    holds = None if saved is None else saved.get(entry.pk, set())
    changed = revisions.records(entry) if holds is None or "journal" in holds else {}
    found = []
    for tracker in registry.all():
        asked = holds is None or (_app_of(tracker) or tracker.slug) in holds
        records = tracker.entry_records(entry) if asked else []
        records += [EntryRecord(label) for label in changed.get(tracker.slug, [])]
        if records:
            found.append((tracker, records))
    return found


def _remove_records(entry: Entry) -> int:
    """Remove what the entry added, then put back what it changed or deleted (Q4)."""
    from agent.registry import registry
    from journal import revisions

    removed = sum(tracker.undo_entry(entry) for tracker in registry.all())
    return removed + revisions.undo_entry(entry)


def undo(entry: Entry, now=None) -> int:
    """Remove everything the entry added, put back what it changed or deleted, and stop
    its unfinished tasks. Returns how many records went or came back."""
    now = now or timezone.now()
    with transaction.atomic():
        if entry.jobs.filter(status=Job.Status.RUNNING).exists():
            raise ValueError(BUSY)
        Clarification.objects.filter(job__entry=entry, status=Clarification.Status.OPEN).update(
            status=Clarification.Status.DISMISSED, answered_at=now
        )
        entry.jobs.filter(status__in=UNFINISHED).update(
            status=Job.Status.SKIPPED, error="The entry was undone.", finished_at=now
        )
        removed = _remove_records(entry)
        entry.undone_at = now
        entry.save(update_fields=["undone_at"])
    return removed


def rerun(entry: Entry) -> int:
    """Remove what the entry added and read it again from the start, as if it had
    just been typed (its original time still counts as when things happened).
    Its old tasks, questions and logs are deleted. Returns how many records went."""
    if entry.source == Entry.Source.QUICK:
        raise ValueError("A quick action has nothing for brigit to read. Undo it instead.")
    with transaction.atomic():
        if entry.jobs.filter(status=Job.Status.RUNNING).exists():
            raise ValueError(BUSY)
        removed = _remove_records(entry)
        entry.jobs.all().delete()
        entry.undone_at = None
        entry.cancelled_at = None
        entry.save(update_fields=["undone_at", "cancelled_at"])
        Job.objects.create(entry=entry, kind=Job.Kind.ANALYSE, status=Job.Status.QUEUED)
    return removed


CANCELLED = "Cancelled with its entry."
STOPPED = "Stopped."


def cancel(entry: Entry, now=None) -> int:
    """Cancel an entry part way (Ben: it kills and unlogs the whole thing). Waiting
    tasks are cancelled, open questions dismissed and what it already added removed.
    A task brigit is running right now is hung up on by the worker within a second
    or so (agent.llm.CancelWatch). Returns how many records went."""
    now = now or timezone.now()
    with transaction.atomic():
        entry = Entry.objects.select_for_update().get(pk=entry.pk)
        if not entry.can_cancel:
            raise ValueError("This entry has already finished, so there is nothing to cancel.")
        entry.cancelled_at = entry.undone_at = now
        entry.save(update_fields=["cancelled_at", "undone_at"])
        entry.jobs.filter(status=Job.Status.RUNNING).update(cancelled_at=now)
        _close_questions(Clarification.objects.filter(job__entry=entry), now)
        entry.jobs.filter(status__in=UNFINISHED).update(
            status=Job.Status.CANCELLED, error=CANCELLED, finished_at=now, cancelled_at=now
        )
        removed = _remove_records(entry)
    return removed


def stop_task(job: Job, now=None) -> int:
    """Stop one task (Ben: undo what that task logged, leave the rest of the entry
    alone). Tasks that wait on it can't run without it, so they are skipped. A running
    task is stopped by the worker, which hangs up on brigit. Returns records removed."""
    now = now or timezone.now()
    with transaction.atomic():
        job = Job.objects.select_for_update().get(pk=job.pk)
        if job.kind != Job.Kind.TASK:
            raise ValueError("Reading the entry is not a task on its own: cancel the entry.")
        if not job.can_stop:
            raise ValueError("This task has already finished.")
        job.cancelled_at = now
        if job.status == Job.Status.RUNNING:
            job.save(update_fields=["cancelled_at", "updated_at"])
            return 0
        return _finish_stopped(job, now)


def stop_cancelled(job: Job, now=None) -> None:
    """The worker noticed its job was stopped or its entry cancelled: finish it."""
    now = now or timezone.now()
    with transaction.atomic():
        entry = Entry.objects.get(pk=job.entry_id)
        if entry.cancelled_at is not None:
            job.status = Job.Status.CANCELLED
            job.error = CANCELLED
            job.locked_until = None
            job.finished_at = now
            job.save()
            sweep_cancelled(entry, now)
        else:
            _finish_stopped(job, now)


def sweep_cancelled(entry: Entry, now=None) -> None:
    """Make a cancelled entry stay cancelled: cancel any task created after the cancel
    (an analysis that was just finishing) and remove anything written in the last
    moment before the worker hung up."""
    now = now or timezone.now()
    entry.refresh_from_db(fields=["cancelled_at", "undone_at"])
    if entry.cancelled_at is None:
        return
    with transaction.atomic():
        _close_questions(Clarification.objects.filter(job__entry=entry), now)
        entry.jobs.filter(status__in=UNFINISHED).update(
            status=Job.Status.CANCELLED, error=CANCELLED, finished_at=now, cancelled_at=now
        )
        _remove_records(entry)


def _finish_stopped(job: Job, now) -> int:
    from agent.registry import registry
    from journal import revisions

    _close_questions(job.clarifications.all(), now)
    job.status = Job.Status.CANCELLED
    job.error = STOPPED
    job.locked_until = None
    job.finished_at = now
    job.save()
    removed = sum(tracker.undo_job(job) for tracker in registry.all())
    removed += revisions.undo_job(job)
    for dependent in job.dependents.filter(status__in=[Job.Status.BLOCKED, Job.Status.QUEUED]):
        dependent.status = Job.Status.SKIPPED
        dependent.error = f"Skipped because task #{job.plan_ref or job.id} was stopped."
        dependent.finished_at = now
        dependent.save()
        _skip_dependents(dependent, now)
    return removed


def restart_task(job: Job) -> None:
    """Put a stopped task back in the queue from the start, as if just planned (Ben:
    stopped tasks can be restarted). Tasks skipped because they waited on it come back
    too, waiting for it again. Its old tool calls, questions and logs are cleared."""
    with transaction.atomic():
        job = Job.objects.select_for_update().select_related("entry").get(pk=job.pk)
        if not job.can_restart:
            raise ValueError("Only a stopped task can be restarted.")
        _reset(job)
        if job.depends_on.exclude(status=Job.Status.DONE).exists():
            job.status = Job.Status.BLOCKED
        job.save()
        _bring_back_dependents(job)


def _reset(job: Job) -> None:
    job.tool_calls.all().delete()
    job.clarifications.all().delete()
    job.llm_calls.all().delete()
    job.status = Job.Status.QUEUED
    job.messages = []
    job.result = job.error = job.worker = ""
    job.attempts = 0
    job.available_at = job.locked_until = None
    job.started_at = job.finished_at = job.cancelled_at = None


def _bring_back_dependents(job: Job) -> None:
    for dependent in job.dependents.filter(status=Job.Status.SKIPPED):
        _reset(dependent)
        dependent.status = Job.Status.BLOCKED
        dependent.save()
        _bring_back_dependents(dependent)


def _close_questions(questions, now) -> None:
    questions.filter(status=Clarification.Status.OPEN).update(
        status=Clarification.Status.DISMISSED, answered_at=now
    )

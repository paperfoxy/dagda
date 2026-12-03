"""The job queue: creating, claiming and finishing jobs.

Claiming is a single conditional UPDATE, so several workers can run at once
without taking the same job. A running job holds a lease (`locked_until`);
if its worker dies, the lease expires and the job goes back to the queue.
"""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from journal.models import Entry, Job

LEASE = timedelta(minutes=5)
BACKOFF = [timedelta(seconds=30), timedelta(minutes=2), timedelta(minutes=10)]


def enqueue_entry(text: str, *, source: str = Entry.Source.WEB, user=None) -> Entry:
    with transaction.atomic():
        entry = Entry.objects.create(text=text, source=source, user=user)
        Job.objects.create(entry=entry, kind=Job.Kind.ANALYSE, status=Job.Status.QUEUED)
    return entry


def claim_next(worker: str, now=None) -> Job | None:
    now = now or timezone.now()
    ready = Job.objects.filter(status=Job.Status.QUEUED).filter(
        Q(available_at__isnull=True) | Q(available_at__lte=now)
    )
    for job_id in ready.order_by("id").values_list("id", flat=True)[:10]:
        claimed = Job.objects.filter(id=job_id, status=Job.Status.QUEUED).update(
            status=Job.Status.RUNNING,
            worker=worker,
            locked_until=now + LEASE,
            attempts=F("attempts") + 1,
            started_at=now,
            updated_at=now,
        )
        if claimed:
            return Job.objects.get(id=job_id)
    return None


def heartbeat(job: Job, now=None) -> None:
    now = now or timezone.now()
    job.locked_until = now + LEASE
    Job.objects.filter(id=job.id, status=Job.Status.RUNNING).update(locked_until=job.locked_until)


def complete(job: Job, result: str, now=None) -> None:
    now = now or timezone.now()
    with transaction.atomic():
        job.status = Job.Status.DONE
        job.result = result
        job.error = ""
        job.locked_until = None
        job.finished_at = now
        job.save()
        _unblock_dependents(job)


def fail(job: Job, error: str, now=None) -> None:
    now = now or timezone.now()
    with transaction.atomic():
        job.status = Job.Status.FAILED
        job.error = error
        job.locked_until = None
        job.finished_at = now
        job.save()
        _skip_dependents(job, now)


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
    job.save()


def release_stale(now=None) -> int:
    """Return jobs whose worker vanished to the queue (or fail them if out of attempts)."""
    now = now or timezone.now()
    count = 0
    for job in Job.objects.filter(status=Job.Status.RUNNING, locked_until__lt=now):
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

    from django.conf import settings

    from journal.models import LLMCallLog

    days = settings.LLM_LOG_DAYS
    if days <= 0:
        return 0
    cutoff = (now or timezone.now()) - timedelta(days=days)
    deleted, _ = LLMCallLog.objects.filter(created_at__lt=cutoff).delete()
    return deleted

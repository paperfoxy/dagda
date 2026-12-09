from datetime import timedelta

import pytest

from journal import queue
from journal.models import Job

pytestmark = pytest.mark.django_db


def _task(entry, status=Job.Status.QUEUED, deps=()):
    job = Job.objects.create(
        entry=entry,
        kind=Job.Kind.TASK,
        tracker="exercise",
        mode="change",
        instruction="x",
        status=status,
    )
    job.depends_on.set(deps)
    return job


def test_enqueue_creates_entry_and_analyse_job(enqueue):
    entry = enqueue("ran 5k")
    job = entry.jobs.get()
    assert job.kind == Job.Kind.ANALYSE
    assert job.status == Job.Status.QUEUED
    assert entry.status == "queued"


def test_claim_takes_oldest_once(enqueue, now):
    first = enqueue("a").jobs.get()
    enqueue("b")
    claimed = queue.claim_next("w1", now)
    assert claimed.id == first.id
    assert claimed.status == Job.Status.RUNNING
    assert claimed.attempts == 1
    assert claimed.locked_until > now
    second = queue.claim_next("w2", now)
    assert second.id != first.id
    assert queue.claim_next("w3", now) is None


def test_claim_respects_backoff(enqueue, now):
    job = enqueue().jobs.get()
    Job.objects.filter(id=job.id).update(available_at=now + timedelta(seconds=30))
    assert queue.claim_next("w", now) is None
    assert queue.claim_next("w", now + timedelta(seconds=31)).id == job.id


def test_stale_job_is_requeued_then_failed(enqueue, now):
    job = enqueue().jobs.get()
    for attempt in range(1, 4):
        claimed = queue.claim_next("w", now)
        assert claimed.attempts == attempt
        now = now + queue.LEASE + timedelta(seconds=1)
        assert queue.release_stale(now) == 1
        claimed.refresh_from_db()
        if attempt < 3:
            assert claimed.status == Job.Status.QUEUED
            now = claimed.available_at
    job.refresh_from_db()
    assert job.status == Job.Status.FAILED
    assert "worker stopped" in job.error


def test_retry_backoff_grows(enqueue, now):
    job = enqueue().jobs.get()
    queue.claim_next("w", now)
    job.refresh_from_db()
    queue.retry_later(job, "down", now)
    assert job.available_at == now + queue.BACKOFF[0]
    queue.claim_next("w", job.available_at)
    job.refresh_from_db()
    queue.retry_later(job, "down", now)
    assert job.available_at == now + queue.BACKOFF[1]


def test_complete_unblocks_only_when_all_inputs_done(enqueue, now):
    entry = enqueue()
    a, b = _task(entry), _task(entry)
    c = _task(entry, Job.Status.BLOCKED, deps=[a, b])
    queue.complete(a, "done a", now)
    c.refresh_from_db()
    assert c.status == Job.Status.BLOCKED
    queue.complete(b, "done b", now)
    c.refresh_from_db()
    assert c.status == Job.Status.QUEUED


def test_fail_skips_dependents_recursively(enqueue, now):
    entry = enqueue()
    a = _task(entry)
    b = _task(entry, Job.Status.BLOCKED, deps=[a])
    c = _task(entry, Job.Status.BLOCKED, deps=[b])
    other = _task(entry)
    queue.fail(a, "boom", now)
    for job in (b, c, other):
        job.refresh_from_db()
    assert b.status == c.status == Job.Status.SKIPPED
    assert other.status == Job.Status.QUEUED


def test_entry_is_queued_until_one_of_its_tasks_runs(enqueue, now):
    entry = enqueue("bench 3x8 at 60, then oats")
    analyse = queue.claim_next("w1", now)
    first = Job.objects.create(
        entry=entry,
        parent=analyse,
        kind=Job.Kind.TASK,
        tracker="exercise",
        mode="change",
        instruction="log bench",
        status=Job.Status.QUEUED,
    )
    second = Job.objects.create(
        entry=entry,
        parent=analyse,
        kind=Job.Kind.TASK,
        tracker="meals",
        mode="change",
        instruction="log oats",
        status=Job.Status.BLOCKED,
    )
    second.depends_on.add(first)
    queue.complete(analyse, "2 tasks", now)
    assert entry.status == "queued"
    queue.claim_next("w1", now)
    assert entry.status == "processing"
    first.refresh_from_db()
    queue.complete(first, "Logged", now)
    second.refresh_from_db()
    assert second.status == Job.Status.QUEUED
    assert entry.status == "queued"


def test_entry_status_follows_the_pipeline(enqueue, now):
    entry = enqueue("bench 3x8 at 60")
    assert entry.status == "queued" and entry.is_active
    analyse = queue.claim_next("w1", now)
    assert entry.status == "analysing"
    task = Job.objects.create(
        entry=entry,
        parent=analyse,
        kind=Job.Kind.TASK,
        tracker="exercise",
        mode="change",
        instruction="log bench",
        status=Job.Status.QUEUED,
    )
    queue.complete(analyse, "1 task", now)
    assert entry.status == "queued" and entry.is_active  # its task waits its turn
    queue.claim_next("w1", now)
    assert entry.status == "processing"
    task.refresh_from_db()
    queue.complete(task, "Logged", now)
    assert entry.status == "done" and not entry.is_active


def test_retrying_analyse_shows_queued(enqueue, now):
    entry = enqueue("ran 5k")
    job = queue.claim_next("w1", now)
    queue.retry_later(job, "brigit down", now)
    assert entry.status == "queued"

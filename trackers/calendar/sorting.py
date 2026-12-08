"""Events with no category sit grey as Uncategorised and go to brigit to sort out,
asking when it can't tell (Ben, 8 Dec). Every tick sweeps up ALL of them, however they
came (phone, feeds, made here, or from before categories existed), except ones the
person chose to leave; one whose task failed is tried again (Ben, 8 Dec 10:15).
Each is its own little entry ("from your calendar") with one task."""

from __future__ import annotations

from datetime import datetime

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from trackers.calendar import services
from trackers.calendar.models import Event

PER_TICK = 10  # a first sync can bring hundreds: brigit gets them a few at a time
TRIES = 3  # a task that keeps failing stops being sent


def waiting():
    """Uncategorised events brigit should be sent now: never sent, or sent and its task
    failed, was cancelled or went missing. A dismissed question counts as an answer."""
    from journal.models import Clarification, Job

    lost = (
        Q(category_job__isnull=True)
        | Q(category_job__status__in=(Job.Status.FAILED, Job.Status.CANCELLED))
        | (
            Q(category_job__status=Job.Status.DONE)
            & ~Q(category_job__clarifications__status=Clarification.Status.DISMISSED)
        )
    )
    return (
        Event.objects.live()
        .filter(category__isnull=True, category_left=False, category_tries__lt=TRIES)
        .filter(Q(category_queued_at__isnull=True) | (Q(category_queued_at__isnull=False) & lost))
        .distinct()
    )


def _text(e: Event) -> str:
    where = "on your phone" if e.source == Event.Source.PHONE else f"in {e.calendar.name}"
    return f"Event with no category, {where}: {services.describe(e)}. Which category is it?"


def file_known_titles() -> int:
    """Q1 (review 5): an uncategorised event whose exact title (any case) already has a
    category on another event is filed the same way, without brigit. The latest such
    event wins. Returns how many were filed."""
    known: dict[str, tuple] = {}
    filed = (
        Event.objects.live()
        .filter(category__isnull=False)
        .prefetch_related("also")
        .order_by("start")  # later ones overwrite earlier: the latest wins
    )
    for e in filed:
        known[e.title.strip().casefold()] = (e.category, list(e.also.all()))
    count = 0
    for e in waiting().filter(category_queued_at__isnull=True):
        found = known.get(e.title.strip().casefold())
        if found is None:
            continue
        main, also = found
        Event.objects.filter(pk=e.pk).update(category=main)
        e.also.set(also)
        if e.calendar.is_default:
            Event.objects.filter(pk=e.pk).update(dirty=True)
        count += 1
    if count:
        from trackers.calendar import sync

        sync.flush_quietly()
    return count


def queue(now: datetime | None = None) -> int:
    """Send the next few uncategorised events to brigit. Returns how many."""
    from journal.models import Entry, Job

    now = now or timezone.now()
    file_known_titles()
    # every one gets asked about, past or future (Ben, 8 Dec): coming ones first,
    # soonest first, then past ones, latest first
    todo = waiting()
    batch = list(todo.filter(end__gte=now).order_by("start")[:PER_TICK])
    batch += list(todo.filter(end__lt=now).order_by("-start")[: PER_TICK - len(batch)])
    sent = 0
    for e in batch:
        with transaction.atomic():
            entry = Entry.objects.create(text=_text(e), source=Entry.Source.CALENDAR, user=e.user)
            job = Job.objects.create(
                entry=entry,
                kind=Job.Kind.TASK,
                tracker="calendar",
                mode=Job.Mode.CHANGE,
                instruction=(
                    f"Set the category of event [id {e.pk}] {services.describe(e)} with "
                    "set_event_category. If it says to ask, ask exactly as it says."
                ),
                status=Job.Status.QUEUED,
            )
            Event.objects.filter(pk=e.pk).update(
                category_queued_at=now, category_job=job, category_tries=F("category_tries") + 1
            )
        sent += 1
    return sent

"""Events that come in from the phone or another calendar with no category sit grey as
Uncategorised, and go to brigit to sort out; brigit asks when it can't tell (Ben, 8 Dec).
Each is its own little entry ("from your calendar") with one task."""

from __future__ import annotations

from datetime import datetime

from django.db import transaction
from django.utils import timezone

from trackers.calendar import services
from trackers.calendar.models import Event

PER_TICK = 10  # a first sync can bring hundreds: brigit gets them a few at a time


def _text(e: Event) -> str:
    where = "your phone" if e.source == Event.Source.PHONE else e.calendar.name
    return f"New event from {where}: {services.describe(e)}. Which category is it?"


def queue(now: datetime | None = None) -> int:
    """Send the next few uncategorised events to brigit. Returns how many."""
    from journal.models import Entry, Job

    now = now or timezone.now()
    # every one gets asked about, past or future (Ben, 8 Dec): coming ones first,
    # soonest first, then past ones, latest first
    todo = Event.objects.live().filter(needs_category=True, category_queued_at__isnull=True)
    batch = list(todo.filter(end__gte=now).order_by("start")[:PER_TICK])
    batch += list(todo.filter(end__lt=now).order_by("-start")[: PER_TICK - len(batch)])
    sent = 0
    for e in batch:
        with transaction.atomic():
            entry = Entry.objects.create(text=_text(e), source=Entry.Source.CALENDAR, user=e.user)
            Job.objects.create(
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
            Event.objects.filter(pk=e.pk).update(category_queued_at=now)
        sent += 1
    return sent

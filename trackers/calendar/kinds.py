"""Events that come in from the phone or another calendar with no kind Dagda knows go to
brigit to sort out, and brigit asks when it can't tell (Ben, 8 Dec). Each one is its own
little entry ("From your calendar") with one task: set_event_kind, or ask_user first."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from trackers.calendar import services
from trackers.calendar.models import Event

AHEAD = timedelta(days=60)  # further off ones wait until they come closer
BEHIND = timedelta(days=1)  # older ones are left as they are, never asked about
PER_TICK = 10  # a first sync can bring hundreds: brigit gets them a few at a time


def _text(e: Event) -> str:
    where = "your phone" if e.source == Event.Source.PHONE else e.calendar.name
    return f"New event from {where}: {services.describe(e)}. What kind of event is it?"


def queue(now: datetime | None = None) -> int:
    """Send the next few events that need a kind to brigit. Returns how many."""
    from journal.models import Entry, Job

    now = now or timezone.now()
    todo = Event.objects.live().filter(needs_kind=True, kind_queued_at__isnull=True)
    # old ones are left alone: nobody needs a kind on last month's dentist
    todo.filter(end__lt=now - BEHIND).update(needs_kind=False)
    sent = 0
    for e in todo.filter(end__gte=now - BEHIND, start__lte=now + AHEAD).order_by("start")[
        :PER_TICK
    ]:
        with transaction.atomic():
            entry = Entry.objects.create(text=_text(e), source=Entry.Source.CALENDAR, user=e.user)
            Job.objects.create(
                entry=entry,
                kind=Job.Kind.TASK,
                tracker="calendar",
                mode=Job.Mode.CHANGE,
                instruction=(
                    f"Set the kind of event [id {e.pk}] {services.describe(e)} with "
                    "set_event_kind. If its title and place don't make the kind clear, ask "
                    "which kind it is first."
                ),
                status=Job.Status.QUEUED,
            )
            Event.objects.filter(pk=e.pk).update(kind_queued_at=now)
        sent += 1
    return sent

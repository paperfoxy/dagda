"""Calendar (Phase 7): events at a date and time, typed ("dentist Tuesday 3pm") and,
from 0.7.2, synced both ways with a CalDAV server (Radicale) so they show on the phone.

Dates here are real calendar dates, not Dagda days: an event at 01:00 on Saturday is on
Saturday (Ben, 7 Dec), and brigit asks when a relative day word could mean either night.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


def new_uid() -> str:
    return f"{uuid.uuid4()}@dagda"


class Calendar(models.Model):
    """A calendar Dagda shows. One is Dagda's own, the one typed events go into; the
    others (from 0.7.3) are read-only."""

    name = models.CharField(max_length=80)
    colour = models.CharField(max_length=20, blank=True, help_text="A CSS colour, or blank")
    writable = models.BooleanField(default=True)
    shown = models.BooleanField(default=True)
    is_default = models.BooleanField(default=False, help_text="Where typed events go")
    # A read-only calendar's .ics link (a Google secret address, another Radicale
    # calendar's address...). Fetched every half hour; its events are replaced each time.
    feed_url = models.CharField(max_length=500, blank=True)
    # CalDAV (0.7.2). The default calendar's collection comes from CALDAV_URL.
    sync_token = models.TextField(blank=True)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    failing_since = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-is_default", "name"]

    def __str__(self) -> str:
        return self.name

    @classmethod
    def default(cls) -> Calendar:
        found = cls.objects.filter(is_default=True).first()
        if found is None:
            found = cls.objects.create(name="Dagda", is_default=True)
        return found


class EventQuerySet(models.QuerySet):
    def live(self):
        """Not cancelled, in a calendar that's shown."""
        return self.filter(cancelled_at__isnull=True, calendar__shown=True)


class Event(models.Model):
    class Kind(models.TextChoices):
        APPOINTMENT = "appointment", "Appointment"
        SOCIAL = "social", "Social"
        WORK = "work", "Work"
        GYM = "gym", "Gym"
        TRAVEL = "travel", "Travel"
        OTHER = "other", "Other"

    class Source(models.TextChoices):
        TYPED = "typed", "Typed"
        PHONE = "phone", "From your phone"
        EMAIL = "email", "From email"  # Phase 15
        FEED = "feed", "From another calendar"

    calendar = models.ForeignKey(Calendar, on_delete=models.CASCADE, related_name="events")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    title = models.CharField(max_length=200)
    # An all-day event runs from 00:00 on its first day to 00:00 after its last day.
    start = models.DateTimeField()
    end = models.DateTimeField()
    all_day = models.BooleanField(default=False)
    location = models.CharField(max_length=200, blank=True)
    notes = models.TextField(blank=True)
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.OTHER)
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.TYPED)
    uid = models.CharField(max_length=255, unique=True, default=new_uid)
    # CalDAV (0.7.2): where it lives on the server, its version there, and the event as
    # the server last had it (so properties Dagda doesn't use, such as alarms, survive).
    href = models.CharField(max_length=500, blank=True)
    etag = models.CharField(max_length=200, blank=True)
    ical = models.TextField(blank=True)
    rrule = models.CharField(max_length=300, blank=True, help_text="Repeat rule (shown in 0.7.3)")
    dirty = models.BooleanField(default=True, help_text="Changed here, not yet on the server")
    # Came from the phone or another calendar with no kind Dagda knows: brigit sorts it
    # out, asking when it can't tell (Ben, 8 Dec).
    needs_kind = models.BooleanField(default=False)
    kind_queued_at = models.DateTimeField(null=True, blank=True)
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="calendar_events",
        on_delete=models.SET_NULL,
        help_text="The entry that added it; undoing that entry removes it.",
    )
    source_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="calendar_events",
        on_delete=models.SET_NULL,
        help_text="The task that added it; stopping that task removes it.",
    )
    # Cancelling keeps the row, so undoing the entry that cancelled it brings it back.
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="cancelled_calendar_events",
        on_delete=models.SET_NULL,
    )
    cancelled_by_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="cancelled_calendar_events",
        on_delete=models.SET_NULL,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = EventQuerySet.as_manager()

    class Meta:
        ordering = ["start", "id"]
        indexes = [models.Index(fields=["start"]), models.Index(fields=["end"])]

    def __str__(self) -> str:
        return f"{self.title} {timezone.localtime(self.start):%Y-%m-%d %H:%M}"

    @property
    def minutes(self) -> int:
        return max(0, round((self.end - self.start).total_seconds() / 60))

    @property
    def first_day(self):
        return timezone.localtime(self.start).date()

    @property
    def last_day(self):
        """The last day it covers (an all-day event's end is the next midnight)."""
        from datetime import timedelta

        end = timezone.localtime(self.end)
        if self.all_day or (end.hour, end.minute) == (0, 0) and self.end > self.start:
            end -= timedelta(minutes=1)
        return max(end.date(), self.first_day)


class PendingDelete(models.Model):
    """An event removed here (an undone entry) that the server still has."""

    href = models.CharField(max_length=500)
    etag = models.CharField(max_length=200, blank=True)
    title = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.title or self.href


class HolidayQuerySet(models.QuerySet):
    def live(self):
        return self.filter(cleared_at__isnull=True)


class Holiday(models.Model):
    """A weekday off, marked in Dagda (Ben, 7 Dec). Weekends always count as holidays and
    aren't stored. Kept here only, never sent to the calendar server."""

    day = models.DateField(unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # brigit can mark and unmark them too; undoing the entry or task puts things back
    source_entry = models.ForeignKey(
        "journal.Entry", null=True, blank=True, related_name="holidays", on_delete=models.SET_NULL
    )
    source_job = models.ForeignKey(
        "journal.Job", null=True, blank=True, related_name="holidays", on_delete=models.SET_NULL
    )
    cleared_at = models.DateTimeField(null=True, blank=True, help_text="Unmarked by brigit")
    cleared_by_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="cleared_holidays",
        on_delete=models.SET_NULL,
    )
    cleared_by_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="cleared_holidays",
        on_delete=models.SET_NULL,
    )

    objects = HolidayQuerySet.as_manager()

    class Meta:
        ordering = ["day"]

    def __str__(self) -> str:
        return f"Holiday {self.day:%Y-%m-%d}"

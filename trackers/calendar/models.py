"""Calendar (Phase 7): events at a date and time, typed ("dentist Tuesday 3pm") and,
from 0.7.2, synced both ways with a CalDAV server (Radicale) so they show on the phone.

Dates here are real calendar dates, not Dagda days: an event at 01:00 on Saturday is on
Saturday (Ben, 7 Dec), and brigit asks when a relative day word could mean either night.
"""

from __future__ import annotations

import re
import uuid
from urllib.parse import unquote, urlsplit

from django.conf import settings
from django.db import models
from django.utils import timezone


def new_uid() -> str:
    return f"{uuid.uuid4()}@dagda"


_UUID = re.compile(r"^[0-9a-f]{8}-?([0-9a-f]{4}-?){3}[0-9a-f]{12}$", re.I)


def own_calendar_name() -> str:
    """The name of Dagda's own calendar: CALDAV_CALENDAR_NAME if set, else the last part
    of CALDAV_URL with - as a space and a capital first letter (.../ben/my-plans/ is
    "My plans"), else "Dagda".
    Radicale's web page names calendars it makes with a random id; that gives "Dagda" too."""
    if settings.CALDAV_CALENDAR_NAME.strip():
        return settings.CALDAV_CALENDAR_NAME.strip()[:80]
    path = urlsplit(settings.CALDAV_URL or "").path.rstrip("/")
    last = unquote(path.rsplit("/", 1)[-1]) if path else ""
    if _UUID.match(last.strip()):
        return "Dagda"
    last = " ".join(last.replace("-", " ").split())  # a - is a space (Ben, 8 Dec)
    if not last:
        return "Dagda"
    return (last[:1].upper() + last[1:])[:80]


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
    # Q2 (review 5): every event that comes in from this calendar with no category of
    # its own is filed here, so brigit needn't ask about each one
    default_category = models.ForeignKey(
        "Category", null=True, blank=True, related_name="+", on_delete=models.SET_NULL
    )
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
            found = cls.objects.create(name=own_calendar_name(), is_default=True)
        elif found.name != (name := own_calendar_name()):
            # .env changed: the name follows it (Ben, 8 Dec)
            cls.objects.filter(pk=found.pk).update(name=name)
            found.name = name
        return found


class Category(models.Model):
    """An event's category (Ben, 8 Dec): none are built in. A new one is made the first time
    the person types a name Dagda hasn't seen, and gets a colour of its own, as far from
    the others' as it can be (categories.pick_hue); colours are changed in Settings."""

    name = models.CharField(max_length=40, unique=True)
    hue = models.PositiveSmallIntegerField(help_text="0-359 on the colour wheel")
    # gym days: the calendar's gym lamps and missed-gym follow these (Ben, 8 Dec)
    is_gym = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "categories"

    def __str__(self) -> str:
        return self.name

    @property
    def css(self) -> str:
        """--kc: the colour glowing on the LCD; --st: the sticker's pastel."""
        return f"--kc: hsl({self.hue} 100% 62%); --st: hsl({self.hue} 85% 82%);"

    @property
    def kclass(self) -> str:
        return f"k-c{self.pk}"

    @property
    def css2(self) -> str:
        """The same colours as a second or third stripe on a sticker."""
        return (
            f"--kc2: hsl({self.hue} 100% 62%); --st2: hsl({self.hue} 85% 82%);",
            f"--kc3: hsl({self.hue} 100% 62%); --st3: hsl({self.hue} 85% 82%);",
        )


class EventQuerySet(models.QuerySet):
    def with_cats(self):
        return self.select_related("calendar", "category").prefetch_related("also")

    def live(self):
        """Not cancelled, in a calendar that's shown."""
        return self.filter(cancelled_at__isnull=True, calendar__shown=True)


class Event(models.Model):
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
    # the main category (the sticker's colour) and any more it also counts as (Ben, 8 Dec:
    # an event can be in several): a sticker in two or three is split between their colours
    category = models.ForeignKey(
        Category, null=True, blank=True, related_name="events", on_delete=models.SET_NULL
    )
    also = models.ManyToManyField(Category, blank=True, related_name="also_events")
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.TYPED)
    uid = models.CharField(max_length=255, unique=True, default=new_uid)
    # CalDAV (0.7.2): where it lives on the server, its version there, and the event as
    # the server last had it (so properties Dagda doesn't use, such as alarms, survive).
    href = models.CharField(max_length=500, blank=True)
    etag = models.CharField(max_length=200, blank=True)
    ical = models.TextField(blank=True)
    rrule = models.CharField(max_length=300, blank=True, help_text="Repeat rule (shown in 0.7.3)")
    dirty = models.BooleanField(default=True, help_text="Changed here, not yet on the server")
    # With no category it shows grey as Uncategorised and goes to brigit to sort out,
    # however it came (Ben, 8 Dec); left = the person chose to keep it that way.
    category_left = models.BooleanField(default=False)
    category_queued_at = models.DateTimeField(null=True, blank=True)
    category_job = models.ForeignKey(
        "journal.Job", null=True, blank=True, related_name="+", on_delete=models.SET_NULL
    )
    category_tries = models.PositiveSmallIntegerField(default=0)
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

    # Undoing an entry that changed this event (journal.revisions) keeps what the server
    # holds now, and sends the old version back to the phone (review 5, Q4).
    RESTORE_KEEP = ("href", "etag", "ical")

    class Meta:
        ordering = ["start", "id"]
        indexes = [models.Index(fields=["start"]), models.Index(fields=["end"])]

    def __str__(self) -> str:
        return f"{self.title} {timezone.localtime(self.start):%Y-%m-%d %H:%M}"

    @property
    def cats(self) -> list[Category]:
        """Every category it's in, the main one first."""
        if not self.category_id:
            return []
        extra = sorted(self.also.all(), key=lambda c: c.name) if self.pk else []
        return [self.category, *(c for c in extra if c.pk != self.category_id)]

    @property
    def kclass(self) -> str:
        """The CSS classes carrying its categories' colours (k-none: grey); with two or
        three, the sticker is split between them (k2/k3 add the other stripes)."""
        cats = self.cats
        if not cats:
            return "k-none"
        names = [cats[0].kclass]
        if len(cats) > 1:
            names += [f"k2-c{cats[1].pk}", "is-multi"]
        if len(cats) > 2:
            names += [f"k3-c{cats[2].pk}", "is-multi3"]
        return " ".join(names)

    @property
    def category_name(self) -> str:
        return " · ".join(c.name for c in self.cats)

    @property
    def is_gym(self) -> bool:
        return any(c.is_gym for c in self.cats)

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

    def after_restore(self) -> None:
        from trackers.calendar import sync

        Event.objects.filter(pk=self.pk, calendar__is_default=True).update(dirty=True)
        self.refresh_from_db()
        sync.push_quietly(self)


class PendingDelete(models.Model):
    """An event removed here (an undone entry) that the server still has."""

    href = models.CharField(max_length=500)
    etag = models.CharField(max_length=200, blank=True)
    title = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return self.title or self.href


class HolidayQuerySet(models.QuerySet):
    def with_cats(self):
        return self.select_related("calendar", "category").prefetch_related("also")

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

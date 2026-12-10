"""Steps (Phase 6): one total per Dagda day (5am to 5am, Ben 6 Dec) per source. A typed
total ("8,500 steps today") stands until the phone sends that day's count through
Health Connect; the phone's count then wins (Ben: synced data takes precedence)."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class StepDay(models.Model):
    class Source(models.TextChoices):
        TYPED = "typed", "Typed"
        DEVICE = "device", "Phone or watch"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    day = models.DateField()
    count = models.PositiveIntegerField()
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.TYPED)
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="step_days",
        on_delete=models.SET_NULL,
        help_text="The entry that set it; undoing that entry removes it.",
    )
    source_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="step_days",
        on_delete=models.SET_NULL,
        help_text="The task that set it; stopping that task removes it.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-day", "source"]
        constraints = [
            models.UniqueConstraint(fields=["day", "source"], name="one_step_total_per_day_source")
        ]

    def __str__(self) -> str:
        return f"{self.count} steps on {self.day} ({self.source})"


class StepBucket(models.Model):
    """A count from Health Connect for a stretch of time (an hour, say). The day's phone
    total (StepDay source "device") is the sum of its buckets."""

    day = models.DateField(db_index=True)
    start = models.DateTimeField()
    end = models.DateTimeField()
    count = models.PositiveIntegerField()
    external_key = models.CharField(max_length=200, unique=True)

    class Meta:
        ordering = ["start"]

    def __str__(self) -> str:
        return f"{self.count} steps from {self.start}"


class StepReading(models.Model):
    """What a calendar date's count stood at when the phone synced. Samsung Health writes
    one record a day to Health Connect, so HC Webhook can only spread it evenly over the
    hours and Dagda cannot tell when the steps were taken. The count it reached by 5am
    is what was walked in the small hours, which belongs to the Dagda day before (Ben,
    10 Dec: steps follow Dagda days)."""

    date = models.DateField()
    seen_at = models.DateTimeField()
    count = models.PositiveIntegerField()

    class Meta:
        ordering = ["date", "seen_at"]
        constraints = [
            models.UniqueConstraint(fields=["date", "seen_at"], name="one_step_reading_per_sync")
        ]

    def __str__(self) -> str:
        return f"{self.count} steps on {self.date} by {self.seen_at}"

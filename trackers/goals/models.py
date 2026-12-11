"""Goals (Phase 9): a target for something a tracker measures (Tracker.metrics()).

Goals are dated (Ben, 11 Dec): changing one ends the old row the day before and starts a
new one, so each past day is judged against the goal that held then. starts_on None means
"since the start"; ends_on None means it still holds."""

from __future__ import annotations

from django.db import models


class Goal(models.Model):
    class Direction(models.TextChoices):
        AT_LEAST = "at_least", "at least"
        AT_MOST = "at_most", "at most"

    class Period(models.TextChoices):
        DAY = "day", "a day"
        WEEK = "week", "a week"
        BY = "by", "by a date"  # a target to reach (weight), judged by its trend

    metric = models.CharField(max_length=32, db_index=True)  # Metric.key: "protein"
    target = models.FloatField()
    direction = models.CharField(max_length=16, choices=Direction.choices)
    period = models.CharField(max_length=8, choices=Period.choices, default=Period.DAY)
    starts_on = models.DateField(null=True, blank=True)
    ends_on = models.DateField(null=True, blank=True)  # the last day it held
    # A target to reach by a date (period "by"): the date, and where it started from.
    due = models.DateField(null=True, blank=True)
    start_value = models.FloatField(null=True, blank=True)
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
        help_text="The entry that set it; undoing that entry removes it.",
    )
    source_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
        help_text="The task that set it; stopping that task removes it.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["metric", "starts_on"]

    def __str__(self) -> str:
        how = self.get_direction_display()
        if self.period == self.Period.BY:
            return f"{self.metric} {self.target:g} by {self.due}"
        return f"{self.metric} {how} {self.target:g} {self.get_period_display()}"

    def holds_on(self, day) -> bool:
        return (self.starts_on is None or self.starts_on <= day) and (
            self.ends_on is None or day <= self.ends_on
        )


class RestDay(models.Model):
    """A day off goals (Ben, 11 Dec: marked by hand on the Goals page): ill, away, a rest.
    It isn't judged, so it neither counts as missed nor breaks a streak."""

    day = models.DateField(unique=True)
    note = models.CharField(max_length=200, blank=True)
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
        help_text="The entry that set it; undoing that entry removes it.",
    )
    source_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
        help_text="The task that set it; stopping that task removes it.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-day"]

    def __str__(self) -> str:
        return f"Rest day {self.day}"

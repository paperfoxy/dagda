"""Sleep (Phase 6): one row per night, from falling asleep to waking. A night counts to
the day Ben wakes on (Ben, 6 Dec), so Saturday's sleep is Friday night into Saturday
morning. Typed for now; Sleep as Android nights arrive through Health Connect later,
with their stages, and take precedence over typed ones."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class Night(models.Model):
    class Source(models.TextChoices):
        TYPED = "typed", "Typed"
        DEVICE = "device", "Sleep as Android"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    asleep_at = models.DateTimeField()
    woke_at = models.DateTimeField()
    # Health Connect stages: [{"stage": "deep", "start": iso, "end": iso}, ...]
    stages = models.JSONField(default=list, blank=True)
    quality = models.CharField(max_length=80, blank=True, help_text='e.g. "rough", "great"')
    notes = models.TextField(blank=True)
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.TYPED)
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="nights",
        on_delete=models.SET_NULL,
        help_text="The entry that added it; undoing that entry removes it.",
    )
    source_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="nights",
        on_delete=models.SET_NULL,
        help_text="The task that added it; stopping that task removes it.",
    )
    external_key = models.CharField(max_length=200, null=True, blank=True, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-woke_at", "-id"]

    def __str__(self) -> str:
        return f"{self.hours:g} h to {self.woke_at:%Y-%m-%d %H:%M}"

    @property
    def day(self):
        """The day it counts to: the Dagda day Ben woke on."""
        from dagda.days import day_of

        return day_of(self.woke_at)

    @property
    def minutes(self) -> int:
        return max(0, round((self.woke_at - self.asleep_at).total_seconds() / 60))

    @property
    def hours(self) -> float:
        return round(self.minutes / 60, 1)

    @property
    def length(self) -> str:
        """ "7 h 45 min" """
        h, m = divmod(self.minutes, 60)
        return f"{h} h {m:02d} min" if m else f"{h} h"

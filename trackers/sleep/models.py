"""Sleep (Phase 6): one row per night, from falling asleep to waking. A night counts to
the day Ben wakes on (Ben, 6 Dec), so Saturday's sleep is Friday night into Saturday
morning. Typed for now; Sleep as Android nights arrive through Health Connect later,
with their stages, and take precedence over typed ones."""

from __future__ import annotations

from django.conf import settings
from django.db import models

# Health Connect sleep stage codes (SleepSessionRecord.STAGE_TYPE_*), which HC Webhook
# sends as text ("4"). Stored by name.
STAGE_NAMES = {
    "0": "unknown",
    "1": "awake",
    "2": "sleeping",
    "3": "out of bed",
    "4": "light",
    "5": "deep",
    "6": "rem",
    "7": "awake in bed",
}
AWAKE_STAGES = {"awake", "out of bed", "awake in bed"}


def stage_name(raw) -> str:
    text = str(raw).strip().lower()
    return STAGE_NAMES.get(text, text.replace("_", " "))


class Night(models.Model):
    class Source(models.TextChoices):
        TYPED = "typed", "Typed"
        DEVICE = "device", "Sleep as Android"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    asleep_at = models.DateTimeField()
    woke_at = models.DateTimeField()
    # Health Connect stages: [{"stage": "deep", "start": iso, "end": iso}, ...], by name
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
    def in_bed_minutes(self) -> int:
        """From falling asleep (or getting into bed) to waking: the whole session."""
        return max(0, round((self.woke_at - self.asleep_at).total_seconds() / 60))

    @property
    def awake_minutes(self) -> int:
        """Awake spells inside the night, from the phone's stages."""
        from datetime import datetime

        seconds = 0.0
        for s in self.stages or []:
            if s.get("stage") in AWAKE_STAGES:
                try:
                    seconds += (
                        datetime.fromisoformat(s["end"]) - datetime.fromisoformat(s["start"])
                    ).total_seconds()
                except (KeyError, TypeError, ValueError):
                    continue
        return round(seconds / 60)

    @property
    def minutes(self) -> int:
        """Time asleep (Ben, 6 Dec): the session less any awake stages it holds."""
        return max(0, self.in_bed_minutes - self.awake_minutes)

    @property
    def hours(self) -> float:
        return round(self.minutes / 60, 1)

    @property
    def length(self) -> str:
        """ "7 h 45 min" """
        h, m = divmod(self.minutes, 60)
        return f"{h} h {m:02d} min" if m else f"{h} h"

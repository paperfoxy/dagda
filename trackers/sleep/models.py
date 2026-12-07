"""Sleep (Phase 6): one row per sleep, from falling asleep to waking. A night counts to
the morning Ben wakes on (Ben, 6 Dec), so Saturday's sleep is Friday night into Saturday
morning. Every sleep from 18:00 the evening before to 14:00 adds up to that night, so an
evening nap before bed is part of it; one ending in the afternoon is a nap (Ben, 7 Dec).
Typed, or Sleep as Android's through Health Connect, which take precedence."""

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

# A night is sleep that ends between 18:00 and 14:00 the next day (Ben, 7 Dec): all of it
# adds up to that morning's night. Sleep ending between 14:00 and 18:00 is a nap.
NIGHT_FROM_H = 18
NIGHT_TO_H = 14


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
        """The day it counts to (Ben, 7 Dec): sleep ending from 18:00 to 14:00 is part of
        the next morning's night, so an evening nap before bed joins the night after it.
        Sleep ending from 14:00 to 18:00 is a daytime nap on its own day."""
        from datetime import timedelta

        from django.utils import timezone

        woke = timezone.localtime(self.woke_at)
        return woke.date() + timedelta(days=1) if woke.hour >= NIGHT_FROM_H else woke.date()

    @property
    def is_nap(self) -> bool:
        """Woke in the afternoon (14:00 to 18:00): a nap, not part of a night."""
        from django.utils import timezone

        return NIGHT_TO_H <= timezone.localtime(self.woke_at).hour < NIGHT_FROM_H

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

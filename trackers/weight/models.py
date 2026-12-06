"""Weigh-ins (Phase 6): body weight, and the body composition the gym's FitQuest scales
give (fat, muscle, body water, metabolic age and rate). Only the weight is required.
The latest weigh-in is the body weight every calorie estimate uses (journal.models.
body_weight_kg); it replaced the old body weight box in Settings."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class WeighIn(models.Model):
    class Source(models.TextChoices):
        TYPED = "typed", "Typed"
        DEVICE = "device", "Phone or scales"
        SETTINGS = "settings", "Old Settings value"
        IMPORT = "import", "Imported file"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    measured_at = models.DateTimeField()
    weight_kg = models.FloatField()
    fat_kg = models.FloatField(null=True, blank=True)
    muscle_kg = models.FloatField(null=True, blank=True)
    water_pct = models.FloatField(null=True, blank=True, help_text="Total body water, %")
    water_intra_pct = models.FloatField(null=True, blank=True, help_text="Intracellular, %")
    water_extra_pct = models.FloatField(null=True, blank=True, help_text="Extracellular, %")
    metabolic_age = models.PositiveSmallIntegerField(null=True, blank=True)
    metabolic_rate_kcal = models.PositiveIntegerField(
        null=True, blank=True, help_text="Resting kcal a day, as the scales give it"
    )
    notes = models.TextField(blank=True)
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.TYPED)
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="weigh_ins",
        on_delete=models.SET_NULL,
        help_text="The entry that added it; undoing that entry removes it.",
    )
    source_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="weigh_ins",
        on_delete=models.SET_NULL,
        help_text="The task that added it; stopping that task removes it.",
    )
    # A Health Connect record id (Phase 6 sync), so a resend changes nothing.
    external_key = models.CharField(max_length=200, null=True, blank=True, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-measured_at", "-id"]
        verbose_name = "weigh-in"

    def __str__(self) -> str:
        return f"{self.weight_kg:g} kg ({self.measured_at:%Y-%m-%d})"

    @property
    def day(self):
        """The Dagda day it counts towards (01:00 belongs to the evening before)."""
        from dagda.days import day_of

        return day_of(self.measured_at)

    @property
    def fat_pct(self) -> float | None:
        if self.fat_kg is None or not self.weight_kg:
            return None
        return round(self.fat_kg / self.weight_kg * 100, 1)

    def bmi(self, height_cm: float | None) -> float | None:
        if not height_cm:
            return None
        metres = height_cm / 100
        return round(self.weight_kg / (metres * metres), 1)

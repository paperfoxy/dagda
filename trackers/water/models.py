"""Water (Phase 6): drinks of water and tea against a daily goal. Ben's own glass,
bottle, mug and big mug are saved with their measured sizes, so "a glass" or a press of
the water button logs the right amount without asking."""

from __future__ import annotations

from django.conf import settings
from django.db import models


def normalise(name: str) -> str:
    return " ".join(name.lower().split())


class Container(models.Model):
    """Something Ben drinks from, with its measured size. ml is blank until measured."""

    name = models.CharField(max_length=40, unique=True, help_text='e.g. "glass", "big mug"')
    ml = models.PositiveIntegerField(null=True, blank=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.ml or '?'} ml)"

    def save(self, *args, **kwargs):
        self.name = normalise(self.name)
        super().save(*args, **kwargs)


class Drink(models.Model):
    class Kind(models.TextChoices):
        WATER = "water", "Water"
        TEA = "tea", "Tea"

    class Source(models.TextChoices):
        TYPED = "typed", "Typed"
        BUTTON = "button", "Button"
        DEVICE = "device", "Phone"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    drunk_at = models.DateTimeField()
    ml = models.PositiveIntegerField()
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.WATER)
    container = models.ForeignKey(
        Container, null=True, blank=True, related_name="drinks", on_delete=models.SET_NULL
    )
    count = models.PositiveSmallIntegerField(default=1, help_text="2 glasses = count 2")
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.TYPED)
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="drinks",
        on_delete=models.SET_NULL,
        help_text="The entry that added it; undoing that entry removes it.",
    )
    source_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="drinks",
        on_delete=models.SET_NULL,
        help_text="The task that added it; stopping that task removes it.",
    )
    external_key = models.CharField(max_length=200, null=True, blank=True, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-drunk_at", "-id"]

    def __str__(self) -> str:
        return f"{self.ml} ml {self.kind} ({self.drunk_at:%Y-%m-%d %H:%M})"

    @property
    def day(self):
        from dagda.days import day_of

        return day_of(self.drunk_at)

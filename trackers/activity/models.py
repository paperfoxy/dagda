"""Activities away from the gym: walks, rides, hikes, climbing, sport, a day out and
about. Loose on purpose: a kind, when, how long, and how far if it fits.
Anything done at the gym belongs to the Gym tracker (trackers.exercise)."""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.urls import reverse


def normalise_kind(kind: str) -> str:
    return " ".join(kind.lower().split())


class Activity(models.Model):
    class Source(models.TextChoices):
        TYPED = "typed", "Typed"
        DEVICE = "device", "Phone or watch"

    class Effort(models.TextChoices):
        EASY = "easy", "Easy"
        MODERATE = "moderate", "Moderate"
        HARD = "hard", "Hard"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    kind = models.CharField(max_length=80, help_text='e.g. "walk", "bike ride", "bubble football"')
    started_at = models.DateTimeField()
    duration_s = models.PositiveIntegerField(null=True, blank=True)
    distance_m = models.FloatField(null=True, blank=True)
    # Ben (5 Dec): for paced kinds, a missing time or distance is worked out from your
    # usual pace. Estimated values show with ~ and never feed back into the pace.
    duration_estimated = models.BooleanField(default=False)
    distance_estimated = models.BooleanField(default=False)
    effort = models.CharField(max_length=16, choices=Effort.choices, blank=True)
    notes = models.TextField(blank=True)
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.TYPED)
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="activities",
        on_delete=models.SET_NULL,
        help_text="The entry that added it; undoing that entry removes it.",
    )
    source_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="activities",
        on_delete=models.SET_NULL,
        help_text="The task that added it; stopping that task removes it.",
    )
    external_key = models.CharField(max_length=200, null=True, blank=True, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-started_at", "-id"]
        verbose_name_plural = "activities"

    def __str__(self) -> str:
        return f"{self.kind} ({self.started_at:%Y-%m-%d})"

    def save(self, *args, **kwargs):
        self.kind = normalise_kind(self.kind) or "activity"
        super().save(*args, **kwargs)

    def get_absolute_url(self) -> str:
        return reverse("activity:activity_detail", args=[self.pk])

    @property
    def day(self):
        """The Dagda day it counts towards (01:00 belongs to the evening before)."""
        from dagda.days import day_of

        return day_of(self.started_at)

    @property
    def title(self) -> str:
        return self.kind[:1].upper() + self.kind[1:]

    @property
    def minutes(self) -> int | None:
        return round(self.duration_s / 60) if self.duration_s else None

    @property
    def km(self) -> float | None:
        return round(self.distance_m / 1000, 2) if self.distance_m else None

    @property
    def estimated(self) -> bool:
        return self.duration_estimated or self.distance_estimated

    @property
    def pace(self) -> str:
        """Minutes per km, e.g. "6:05 /km", for walks, runs and hikes; km/h for rides."""
        if not (self.duration_s and self.distance_m):
            return ""
        from trackers.activity.calories import is_ride

        if is_ride(self.kind):
            return f"{self.distance_m / 1000 / (self.duration_s / 3600):.1f} km/h"
        per_km = self.duration_s / (self.distance_m / 1000)
        minutes, seconds = divmod(round(per_km), 60)
        return f"{minutes}:{seconds:02d} /km"

    @property
    def pace_parts(self) -> tuple[str, str]:
        """The pace split into its number and unit for a meter: ("6:05", "/km")."""
        value, _, unit = self.pace.partition(" ")
        return value, unit or "pace"


class ActivityPart(models.Model):
    """One watch session of an activity the watch broke into pieces (Ben, 6 Dec): it
    paused and restarted during one walk, so close-together walks are joined into one
    activity, walk / rest / walk. The activity's time is the moving time (its parts)."""

    activity = models.ForeignKey(Activity, related_name="parts", on_delete=models.CASCADE)
    external_key = models.CharField(max_length=200, unique=True)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField()
    distance_m = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["started_at"]

    def __str__(self) -> str:
        return f"{self.activity.kind} part {self.started_at:%H:%M}"

    @property
    def seconds(self) -> int:
        return int((self.ended_at - self.started_at).total_seconds())


class UnknownSession(models.Model):
    """A watch session of type "other workout" (Ben, 6 Dec: often wrong). One that lines
    up with a Gym workout or an activity is dropped; the rest wait here, and brigit's
    question drawer asks what it was (trackers.activity.unknown)."""

    external_key = models.CharField(max_length=200, unique=True)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField()
    distance_m = models.FloatField(null=True, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    asked = models.ForeignKey(
        "journal.Clarification",
        null=True,
        blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
    )
    done = models.BooleanField(default=False, help_text="Answered, dismissed or dropped.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self) -> str:
        return f"other workout {self.started_at:%Y-%m-%d %H:%M}"

    @property
    def seconds(self) -> int:
        return int((self.ended_at - self.started_at).total_seconds())

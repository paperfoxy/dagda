from __future__ import annotations

from django.conf import settings
from django.db import models
from django.urls import reverse


class Source(models.TextChoices):
    TYPED = "typed", "Typed"
    STRONG = "strong", "Strong import"


def normalise_name(name: str) -> str:
    return " ".join(name.lower().split())


class ExerciseType(models.Model):
    """The exercise catalogue, e.g. "Bench Press (Barbell)"."""

    name = models.CharField(max_length=120)
    key = models.CharField(max_length=120, unique=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        self.key = normalise_name(self.name)
        super().save(*args, **kwargs)


class Workout(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    name = models.CharField(max_length=120, blank=True)
    started_at = models.DateTimeField()
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    notes = models.TextField(blank=True)
    source = models.CharField(max_length=16, choices=Source.choices, default=Source.TYPED)
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="workouts",
        on_delete=models.SET_NULL,
    )
    external_key = models.CharField(max_length=200, null=True, blank=True, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-started_at", "-id"]

    def __str__(self) -> str:
        return f"{self.name or 'Workout'} ({self.started_at:%Y-%m-%d})"

    def get_absolute_url(self) -> str:
        return reverse("exercise:workout_detail", args=[self.pk])


class WorkoutExercise(models.Model):
    workout = models.ForeignKey(Workout, related_name="exercises", on_delete=models.CASCADE)
    exercise = models.ForeignKey(ExerciseType, related_name="uses", on_delete=models.PROTECT)
    order = models.PositiveSmallIntegerField(default=1)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["workout", "order", "id"]

    def __str__(self) -> str:
        return f"{self.exercise} in {self.workout}"


class Set(models.Model):
    class Kind(models.TextChoices):
        NORMAL = "normal", "Normal"
        WARMUP = "warmup", "Warm-up"
        DROP = "drop", "Drop set"
        FAILURE = "failure", "To failure"

    workout_exercise = models.ForeignKey(
        WorkoutExercise, related_name="sets", on_delete=models.CASCADE
    )
    order = models.PositiveSmallIntegerField(default=1)
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.NORMAL)
    reps = models.PositiveIntegerField(null=True, blank=True)
    weight_kg = models.FloatField(null=True, blank=True)
    distance_m = models.FloatField(null=True, blank=True)
    duration_s = models.PositiveIntegerField(null=True, blank=True)
    rpe = models.FloatField(null=True, blank=True)
    notes = models.TextField(blank=True)
    external_key = models.CharField(max_length=240, null=True, blank=True, unique=True)

    class Meta:
        ordering = ["workout_exercise", "order", "id"]

    def __str__(self) -> str:
        parts = []
        if self.reps is not None:
            parts.append(f"{self.reps} reps")
        if self.weight_kg is not None:
            parts.append(f"{self.weight_kg:g} kg")
        if self.distance_m is not None:
            parts.append(f"{self.distance_m / 1000:g} km")
        if self.duration_s is not None:
            minutes, seconds = divmod(self.duration_s, 60)
            parts.append(f"{minutes}:{seconds:02d}")
        return ", ".join(parts) or "set"

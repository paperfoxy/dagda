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
    met = models.FloatField(
        null=True,
        blank=True,
        help_text="Effort in METs for calorie estimates. Leave blank to guess from the name.",
    )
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
    # Where it happened (Ben, 8 Dec): a session at home is still Gym, but it doesn't
    # count as a gym visit (lamps, 4-week count, calendar gym ticks).
    at_home = models.BooleanField(default=False)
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

    def best_set(self):
        """The set Strong would headline: heaviest, then longest, then most reps."""
        sets = [s for s in self.sets.all() if s.kind != Set.Kind.WARMUP] or list(self.sets.all())
        if not sets:
            return None
        return max(
            sets,
            key=lambda s: (s.weight_kg or 0, s.distance_m or 0, s.duration_s or 0, s.reps or 0),
        )

    def set_count(self) -> int:
        """Working sets, as Strong counts them (all sets if every one is a warm-up)."""
        sets = list(self.sets.all())
        return sum(1 for s in sets if s.kind != Set.Kind.WARMUP) or len(sets)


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
    source_entry = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="sets",
        on_delete=models.SET_NULL,
        help_text="The entry that added it; undoing that entry removes it.",
    )
    source_job = models.ForeignKey(
        "journal.Job",
        null=True,
        blank=True,
        related_name="sets",
        on_delete=models.SET_NULL,
        help_text="The task that added it; stopping that task removes it.",
    )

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

    def summary(self) -> str:
        """Short Strong-style label, e.g. "60 kg × 8", "5 km in 27:00"."""
        if self.weight_kg is not None and self.reps is not None:
            return f"{self.weight_kg:g} kg × {self.reps}"
        parts = []
        if self.distance_m is not None:
            parts.append(f"{self.distance_m / 1000:g} km")
        if self.duration_s is not None:
            minutes, seconds = divmod(self.duration_s, 60)
            parts.append(f"{minutes}:{seconds:02d}")
        if parts:
            return " in ".join(parts)
        return str(self)


class WatchSession(models.Model):
    """A watch session (stationary bike, weight machines...) from Health Connect that
    fits a Gym workout's time. Sessions that fit none are Out and about activities;
    see trackers.exercise.watch."""

    external_key = models.CharField(max_length=200, unique=True)
    kind = models.CharField(max_length=80)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField()
    distance_m = models.FloatField(null=True, blank=True)
    steps = models.PositiveIntegerField(null=True, blank=True)
    origin = models.CharField(
        max_length=120, blank=True, help_text="The app that wrote it to Health Connect."
    )
    workout = models.ForeignKey(
        Workout, null=True, blank=True, related_name="watch_sessions", on_delete=models.SET_NULL
    )
    asked = models.ForeignKey(
        "journal.Entry",
        null=True,
        blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
        help_text="The entry made to ask what was done in it.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self) -> str:
        return f"{self.kind} from the watch ({self.started_at:%Y-%m-%d %H:%M})"

    @property
    def minutes(self) -> int:
        return round((self.ended_at - self.started_at).total_seconds() / 60)

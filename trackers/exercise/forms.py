from __future__ import annotations

from datetime import datetime

from django import forms
from django.forms import BaseModelFormSet, modelformset_factory
from django.utils import timezone

from trackers.exercise.models import Set, Workout


class WorkoutForm(forms.ModelForm):
    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    time = forms.TimeField(widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"))
    duration_minutes = forms.IntegerField(
        label="Duration (min)", min_value=0, max_value=1440, required=False
    )

    class Meta:
        model = Workout
        fields = ["name", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            local = timezone.localtime(self.instance.started_at)
            self.initial.setdefault("date", local.date())
            self.initial.setdefault("time", local.time().replace(second=0, microsecond=0))
            if self.instance.duration_seconds:
                self.initial.setdefault(
                    "duration_minutes", round(self.instance.duration_seconds / 60)
                )

    def save(self, commit=True):
        workout = super().save(commit=False)
        workout.started_at = datetime.combine(
            self.cleaned_data["date"], self.cleaned_data["time"], timezone.get_current_timezone()
        )
        minutes = self.cleaned_data.get("duration_minutes")
        workout.duration_seconds = minutes * 60 if minutes else None
        if commit:
            workout.save()
        return workout


class SetForm(forms.ModelForm):
    distance_km = forms.FloatField(label="km", min_value=0, max_value=500, required=False)
    duration_minutes = forms.FloatField(label="min", min_value=0, max_value=1440, required=False)

    class Meta:
        model = Set
        fields = ["kind", "reps", "weight_kg"]
        labels = {"weight_kg": "kg"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        s = self.instance
        if s.pk:
            if s.distance_m is not None:
                self.initial.setdefault("distance_km", round(s.distance_m / 1000, 3))
            if s.duration_s is not None:
                self.initial.setdefault("duration_minutes", round(s.duration_s / 60, 2))

    def clean(self):
        data = super().clean()
        if self.has_changed() and not data.get("DELETE"):
            values = [data.get(k) for k in ("reps", "weight_kg", "distance_km", "duration_minutes")]
            if all(v is None for v in values):
                raise forms.ValidationError("A set needs reps, weight, distance or time.")
        return data

    def save(self, commit=True):
        s = super().save(commit=False)
        km = self.cleaned_data.get("distance_km")
        minutes = self.cleaned_data.get("duration_minutes")
        s.distance_m = km * 1000 if km is not None else None
        s.duration_s = round(minutes * 60) if minutes is not None else None
        if commit:
            s.save()
        return s


class BaseSetFormSet(BaseModelFormSet):
    def __init__(self, *args, workout_exercise=None, **kwargs):
        self.workout_exercise = workout_exercise
        kwargs.setdefault("queryset", workout_exercise.sets.all())
        super().__init__(*args, **kwargs)

    def save_new(self, form, commit=True):
        s = form.save(commit=False)
        s.workout_exercise = self.workout_exercise
        last = self.workout_exercise.sets.order_by("-order").first()
        s.order = (last.order + 1) if last else 1
        if commit:
            s.save()
        return s


SetFormSet = modelformset_factory(
    Set, form=SetForm, formset=BaseSetFormSet, extra=1, can_delete=True
)

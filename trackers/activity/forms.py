from __future__ import annotations

from datetime import datetime

from django import forms
from django.utils import timezone

from trackers.activity.models import Activity


class ActivityForm(forms.ModelForm):
    date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    time = forms.TimeField(widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M"))
    duration_minutes = forms.IntegerField(label="Length (min)", min_value=1, max_value=1440)
    distance_km = forms.FloatField(label="Distance (km)", min_value=0, required=False)

    class Meta:
        model = Activity
        fields = ["kind", "effort", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        a = self.instance
        if a.pk:
            local = timezone.localtime(a.started_at)
            self.initial.setdefault("date", local.date())
            self.initial.setdefault("time", local.time().replace(second=0, microsecond=0))
            if a.duration_s:
                self.initial.setdefault("duration_minutes", round(a.duration_s / 60))
            if a.distance_m:
                self.initial.setdefault("distance_km", round(a.distance_m / 1000, 2))

    def save(self, commit=True):
        a = super().save(commit=False)
        a.started_at = datetime.combine(
            self.cleaned_data["date"], self.cleaned_data["time"], timezone.get_current_timezone()
        )
        a.duration_s = self.cleaned_data["duration_minutes"] * 60
        km = self.cleaned_data.get("distance_km")
        a.distance_m = km * 1000 if km else None
        if commit:
            a.save()
        return a

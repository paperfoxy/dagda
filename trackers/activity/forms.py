from __future__ import annotations

from django import forms
from django.utils import timezone

from dagda import days
from trackers.activity import pace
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
            self.initial.setdefault("date", days.day_of(local))
            self.initial.setdefault("time", local.time().replace(second=0, microsecond=0))
            if a.duration_s:
                self.initial.setdefault("duration_minutes", round(a.duration_s / 60))
            if a.distance_m:
                self.initial.setdefault("distance_km", round(a.distance_m / 1000, 2))

    def save(self, commit=True):
        a = super().save(commit=False)
        a.started_at = days.at_on(self.cleaned_data["date"], self.cleaned_data["time"])
        a.duration_s = self.cleaned_data["duration_minutes"] * 60
        km = self.cleaned_data.get("distance_km")
        a.distance_m = km * 1000 if km else None
        # A value you type is a measurement; one worked out from the other is redone
        # from your new value (Ben, 5 Dec: estimates come from your usual pace).
        time_typed = "duration_minutes" in self.changed_data
        km_typed = "distance_km" in self.changed_data
        if time_typed:
            a.duration_estimated = False
        if km_typed:
            a.distance_estimated = False
        if time_typed and a.distance_estimated:
            a.distance_m, a.distance_estimated = None, False
            pace.fill_in(a)
        elif km_typed and a.duration_estimated and a.distance_m:
            a.duration_s, a.duration_estimated = None, False
            pace.fill_in(a)
        if commit:
            a.save()
        return a

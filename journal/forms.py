from django import forms

from dagda import themes


class EntryForm(forms.Form):
    text = forms.CharField(
        max_length=4000,
        strip=True,
        widget=forms.Textarea(
            attrs={
                "rows": 1,
                "aria-label": "What happened?",
                "data-grow": "",
                "data-enter-sends": "",
            }
        ),
    )


class ProfileForm(forms.Form):
    height_cm = forms.FloatField(label="Height (cm)", min_value=50, max_value=260, required=False)
    day_starts_late = forms.BooleanField(label="Day starts at 5am", required=False)
    theme = forms.ChoiceField(choices=themes.choices, widget=forms.RadioSelect, required=False)

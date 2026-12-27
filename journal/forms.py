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


class BodyForm(forms.Form):
    height_cm = forms.FloatField(
        label="Height",
        min_value=50,
        max_value=260,
        required=False,
        error_messages=dict.fromkeys(
            ("invalid", "min_value", "max_value"), "between 50 and 260 cm."
        ),
    )
    day_starts_late = forms.BooleanField(label="Day starts at 5am", required=False)


class ThemeForm(forms.Form):
    theme = forms.ChoiceField(choices=themes.choices, widget=forms.RadioSelect)

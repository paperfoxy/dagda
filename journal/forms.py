from django import forms

from dagda import themes


class EntryForm(forms.Form):
    text = forms.CharField(
        max_length=4000,
        strip=True,
        widget=forms.Textarea(
            attrs={"rows": 2, "placeholder": "e.g. bench 3x8 at 60, then a 5k run in 27 minutes"}
        ),
    )


class ProfileForm(forms.Form):
    body_weight_kg = forms.FloatField(
        label="Body weight (kg)", min_value=20, max_value=400, required=False
    )
    theme = forms.ChoiceField(choices=themes.choices, widget=forms.RadioSelect, required=False)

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
    body_weight_kg = forms.FloatField(
        label="Body weight (kg)", min_value=20, max_value=400, required=False
    )
    kcal_target = forms.IntegerField(
        label="Calories (kcal)", min_value=500, max_value=10000, required=False
    )
    protein_target_g = forms.IntegerField(
        label="Protein (g)", min_value=0, max_value=1000, required=False
    )
    carbs_target_g = forms.IntegerField(
        label="Carbs (g)", min_value=0, max_value=2000, required=False
    )
    fat_target_g = forms.IntegerField(label="Fat (g)", min_value=0, max_value=1000, required=False)
    day_starts_late = forms.BooleanField(label="Day starts at 5am", required=False)
    theme = forms.ChoiceField(choices=themes.choices, widget=forms.RadioSelect, required=False)

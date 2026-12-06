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
    birth_year = forms.IntegerField(
        label="Year born", min_value=1900, max_value=2030, required=False
    )
    sex = forms.ChoiceField(
        label="Sex", required=False, choices=[("", "–"), ("male", "Male"), ("female", "Female")]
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
    steps_goal = forms.IntegerField(label="Steps", min_value=100, max_value=100000, required=False)
    active_min_goal = forms.IntegerField(
        label="Active minutes", min_value=1, max_value=740, required=False
    )
    kcal_burned_goal = forms.IntegerField(
        label="Calories burned (kcal)", min_value=10, max_value=10000, required=False
    )
    gym_visits_goal = forms.IntegerField(
        label="Gym visits a week", min_value=1, max_value=7, required=False
    )
    water_goal_ml = forms.IntegerField(
        label="Water a day (ml)", min_value=250, max_value=10000, required=False
    )
    sleep_goal_h = forms.FloatField(
        label="Sleep a night (hours)", min_value=3, max_value=14, required=False
    )
    day_starts_late = forms.BooleanField(label="Day starts at 5am", required=False)
    theme = forms.ChoiceField(choices=themes.choices, widget=forms.RadioSelect, required=False)

from __future__ import annotations

from django import forms
from django.forms import modelformset_factory

from trackers.meals.models import Food, Meal, MealItem


class MealForm(forms.ModelForm):
    class Meta:
        model = Meal
        fields = ["meal_type", "date", "time", "notes"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }


class MealItemForm(forms.ModelForm):
    class Meta:
        model = MealItem
        fields = ["grams", "servings", "cooked_grams"]

    def clean(self):
        data = super().clean()
        if data.get("DELETE"):
            return data
        grams, servings = data.get("grams"), data.get("servings")
        if (grams is None) == (servings is None):
            raise forms.ValidationError("Give grams or servings, not both.")
        if (grams or servings) <= 0:
            raise forms.ValidationError("The amount must be more than 0.")
        try:
            self.instance.food.nutrition_for(grams=grams, servings=servings)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return data


MealItemFormSet = modelformset_factory(MealItem, form=MealItemForm, extra=0, can_delete=True)


class FoodForm(forms.ModelForm):
    class Meta:
        model = Food
        fields = [
            "name",
            "basis",
            "serving_label",
            "serving_grams",
            "kcal",
            "protein_g",
            "carbs_g",
            "fat_g",
            "fibre_g",
            "is_raw",
            "is_ingredient",
        ]
        labels = {
            "protein_g": "Protein (g)",
            "carbs_g": "Carbs (g)",
            "fat_g": "Fat (g)",
            "fibre_g": "Fibre (g)",
            "serving_grams": "Serving weight (g)",
            "is_raw": "Raw or dry values",
            "is_ingredient": "Ingredient only",
        }

    def clean_name(self):
        from trackers.meals.models import normalise_name

        name = " ".join(self.cleaned_data["name"].split())
        clash = Food.objects.filter(key=normalise_name(name)).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError("Another food already has this name.")
        return name

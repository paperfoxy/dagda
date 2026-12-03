"""Foods, recipes and meals.

Every nutrition number on a Food is for its basis: per 100 g, or per serving
(such as "1 egg"). A meal item's totals are always worked out from its amount
and the food's values, never stored, so correcting a food fixes every meal
that used it.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings
from django.db import models
from django.urls import reverse

NUTRIENTS = ("kcal", "protein_g", "carbs_g", "fat_g", "fibre_g")


def normalise_name(name: str) -> str:
    return " ".join(name.lower().split())


@dataclass
class Nutrition:
    kcal: float = 0.0
    protein_g: float = 0.0
    carbs_g: float = 0.0
    fat_g: float = 0.0
    fibre_g: float = 0.0
    estimated: bool = False  # any part came from an estimate

    def __add__(self, other: Nutrition) -> Nutrition:
        return Nutrition(
            *(getattr(self, n) + getattr(other, n) for n in NUTRIENTS),
            estimated=self.estimated or other.estimated,
        )

    def scaled(self, factor: float) -> Nutrition:
        return Nutrition(*(getattr(self, n) * factor for n in NUTRIENTS), estimated=self.estimated)

    def label(self) -> str:
        """Short text for the model and pages, e.g. "520 kcal, P 30 g, C 60 g, F 15 g"."""
        text = (
            f"{self.kcal:.0f} kcal, P {self.protein_g:.0f} g, C {self.carbs_g:.0f} g, "
            f"F {self.fat_g:.0f} g"
        )
        return f"~{text}" if self.estimated else text


class Food(models.Model):
    class Basis(models.TextChoices):
        PER_100G = "100g", "per 100 g"
        PER_SERVING = "serving", "per serving"

    name = models.CharField(max_length=120)
    key = models.CharField(max_length=120, unique=True, editable=False)
    basis = models.CharField(max_length=8, choices=Basis.choices, default=Basis.PER_100G)
    serving_label = models.CharField(
        max_length=60, blank=True, help_text='What one serving is, e.g. "1 egg" or "1 slice".'
    )
    serving_grams = models.FloatField(
        null=True, blank=True, help_text="Weight of one serving, if known."
    )
    kcal = models.FloatField(default=0)
    protein_g = models.FloatField(default=0)
    carbs_g = models.FloatField(default=0)
    fat_g = models.FloatField(default=0)
    fibre_g = models.FloatField(null=True, blank=True, help_text="Leave blank if unknown.")
    is_estimate = models.BooleanField(
        default=False, help_text="Values were guessed by the model; correct them once here."
    )
    is_recipe = models.BooleanField(default=False)
    recipe_servings = models.FloatField(
        null=True, blank=True, help_text="For recipes: how many servings the whole recipe makes."
    )
    cooked_grams = models.FloatField(
        null=True, blank=True, help_text="For recipes: weight once cooked, if known."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs):
        self.key = normalise_name(self.name)
        super().save(*args, **kwargs)

    def get_absolute_url(self) -> str:
        return reverse("meals:food_edit", args=[self.pk])

    @property
    def values(self) -> Nutrition:
        # Unknown fibre counts as 0 in totals.
        return Nutrition(*(getattr(self, n) or 0 for n in NUTRIENTS), estimated=self.is_estimate)

    def basis_label(self) -> str:
        if self.basis == self.Basis.PER_SERVING:
            return f"per {self.serving_label or 'serving'}"
        return "per 100 g"

    def nutrition_for(self, *, grams: float | None = None, servings: float | None = None):
        """Nutrition for an amount given in grams or servings."""
        if (grams is None) == (servings is None):
            raise ValueError("Give grams or servings, not both or neither.")
        if self.basis == self.Basis.PER_100G:
            if grams is None:
                if not self.serving_grams:
                    raise ValueError(
                        f"{self.name} is measured per 100 g and has no serving weight; give grams."
                    )
                grams = servings * self.serving_grams
            return self.values.scaled(grams / 100)
        if servings is None:
            if not self.serving_grams:
                raise ValueError(
                    f"{self.name} is measured per {self.serving_label or 'serving'} and has "
                    "no serving weight; give servings."
                )
            servings = grams / self.serving_grams
        return self.values.scaled(servings)


class RecipeItem(models.Model):
    """One ingredient of a recipe (a Food with is_recipe)."""

    recipe = models.ForeignKey(Food, related_name="ingredients", on_delete=models.CASCADE)
    food = models.ForeignKey(Food, related_name="used_in", on_delete=models.PROTECT)
    grams = models.FloatField(null=True, blank=True)
    servings = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.food} in {self.recipe}"

    def nutrition(self) -> Nutrition:
        return self.food.nutrition_for(grams=self.grams, servings=self.servings)

    def weight(self) -> float | None:
        if self.grams is not None:
            return self.grams
        if self.food.serving_grams:
            return self.servings * self.food.serving_grams
        return None


class Meal(models.Model):
    class Type(models.TextChoices):
        BREAKFAST = "breakfast", "Breakfast"
        LUNCH = "lunch", "Lunch"
        DINNER = "dinner", "Dinner"
        SNACK = "snack", "Snack"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    date = models.DateField()
    meal_type = models.CharField(max_length=12, choices=Type.choices)
    time = models.TimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    source_entry = models.ForeignKey(
        "journal.Entry", null=True, blank=True, related_name="meals", on_delete=models.SET_NULL
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "time", "id"]

    def __str__(self) -> str:
        return f"{self.get_meal_type_display()} on {self.date:%a %d %b}"

    def get_absolute_url(self) -> str:
        return reverse("meals:day", args=[self.date.isoformat()])

    def nutrition(self) -> Nutrition:
        total = Nutrition()
        for item in self.items.all():
            total = total + item.nutrition()
        return total


class MealItem(models.Model):
    meal = models.ForeignKey(Meal, related_name="items", on_delete=models.CASCADE)
    food = models.ForeignKey(Food, related_name="meal_items", on_delete=models.PROTECT)
    grams = models.FloatField(null=True, blank=True)
    servings = models.FloatField(null=True, blank=True)
    cooked_grams = models.FloatField(
        null=True,
        blank=True,
        help_text="Weight once cooked, when the amount above is raw or dry. "
        "The nutrition still comes from the raw amount.",
    )

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.amount_label()} {self.food}"

    def nutrition(self) -> Nutrition:
        return self.food.nutrition_for(grams=self.grams, servings=self.servings)

    def amount_label(self) -> str:
        if self.cooked_grams:
            raw = f"{self.grams:g} g" if self.grams is not None else f"{self.servings:g} ×"
            return f"{self.cooked_grams:g} g cooked ({raw} raw)"
        if self.grams is not None:
            return f"{self.grams:g} g"
        label = self.food.serving_label or "serving"
        if self.servings == 1 and self.food.serving_label:
            return label  # "1 banana", not "1 × 1 banana"
        return f"{self.servings:g} × {label}"

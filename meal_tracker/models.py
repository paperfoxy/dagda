from django.db import models
from django.utils import timezone


class Ingredient(models.Model):
    """
    Base nutritional data for whole foods.
    Used by the LLM to calculate exact macros for simple items.
    """
    name = models.CharField(max_length=255, db_index=True, unique=True)
    calories_per_100g = models.FloatField()
    protein_per_100g = models.FloatField()
    fat_per_100g = models.FloatField()
    carbs_per_100g = models.FloatField()

    class Meta:
        verbose_name_plural = "Ingredients"
        ordering = ['name']

    def __str__(self):
        return self.name


class Food(models.Model):
    """
    A specific food item that can be logged.
    Can be a 'pre-bought' item (direct macros) or composed of Ingredients.
    """
    name = models.CharField(max_length=255, db_index=True)
    # For pre-bought or complex meals, we store the macro for a standard serving (100g)
    # or a specific quantity defined in the component.
    is_pre_purchased = models.BooleanField(default=False)

    # If is_pre_purchased is True, these are the macros for the specific quantity_grams logged in MealItem.
    # If False, macros are derived from FoodComponent.
    calories = models.FloatField(null=True, blank=True)
    protein = models.FloatField(null=True, blank=True)
    fat = models.FloatField(null=True, blank=True)
    carbs = models.FloatField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('name',)
        ordering = ['name']

    def __str__(self):
        return self.name


class FoodComponent(models.Model):
    """
    Links a Food to its Ingredients (for whole food meals).
    """
    food = models.ForeignKey(Food, related_name='components', on_delete=models.CASCADE)
    ingredient = models.ForeignKey(Ingredient, on_delete=models.CASCADE)
    amount_grams = models.FloatField()

    def get_component_macros(self):
        """Calculates macros for this specific component amount."""
        factor = self.amount_grams / 100.0
        return {
            'calories': self.ingredient.calories_per_100g * factor,
            'protein': self.ingredient.protein_per_100g * factor,
            'fat': self.ingredient.fat_per_100g * factor,
            'carbs': self.ingredient.carbs_per_100g * factor
        }

    def __str__(self):
        return f"{self.food.name} -> {self.ingredient.name}"


class Meal(models.Model):
    date = models.DateField(default=timezone.localdate)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-created_at']

    def get_total_macros(self):
        totals = {'calories': 0, 'protein': 0, 'fat': 0, 'carbs': 0}
        for item in self.items.all():
            totals['calories'] += item.get_total_calories()
            totals['protein'] += item.get_total_protein()
            totals['fat'] += item.get_total_fat()
            totals['carbs'] += item.get_total_carbs()
        return totals

    def __str__(self):
        return f"Meal on {self.date} (ID: {self.id})"


class MealItem(models.Model):
    meal = models.ForeignKey(Meal, related_name='items', on_delete=models.CASCADE)
    food = models.ForeignKey(Food, related_name='meal_items', on_delete=models.CASCADE)
    quantity_grams = models.FloatField()
    is_estimated = models.BooleanField(default=False)
    # If estimated, store the raw macros provided by LLM/Label for this specific quantity
    raw_calories = models.FloatField(null=True, blank=True)
    raw_protein = models.FloatField(null=True, blank=True)
    raw_fat = models.FloatField(null=True, blank=True)
    raw_carbs = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def get_total_calories(self):
        if self.is_estimated and self.raw_calories is not None:
            return self.raw_calories
        if self.food.is_pre_purchased and self.food.calories is not None:
            # If food is pre-purchased, we assume the stored macros in Food are for 100g
            return (self.food.calories / 100) * self.quantity_grams
        # Calculate from components
        total = 0
        for comp in self.food.components.all():
            total += comp.get_component_macros()['calories']
        return total

    def get_total_protein(self):
        if self.is_estimated and self.raw_protein is not None:
            return self.raw_protein
        if self.food.is_pre_purchased and self.food.protein is not None:
            return (self.food.protein / 100) * self.quantity_grams
        total = 0
        for comp in self.food.components.all():
            total += comp.get_component_macros()['protein']
        return total

    def get_total_fat(self):
        if self.is_estimated and self.raw_fat is not None:
            return self.raw_fat
        if self.food.is_pre_purchased and self.food.fat is not None:
            return (self.food.fat / 100) * self.quantity_grams
        total = 0
        for comp in self.food.components.all():
            total += comp.get_component_macros()['fat']
        return total

    def get_total_carbs(self):
        if self.is_estimated and self.raw_carbs is not None:
            return self.raw_carbs
        if self.food.is_pre_purchased and self.food.carbs is not None:
            return (self.food.carbs / 100) * self.quantity_grams
        total = 0
        for comp in self.food.components.all():
            total += comp.get_component_macros()['carbs']
        return total

    def __str__(self):
        return f"{self.food.name} ({self.quantity_grams}g)"


class QuestionSession(models.Model):
    """
    Tracks when the LLM needs clarification from the user.
    """
    STATUS_PENDING = 'PENDING'
    STATUS_ANSWERED = 'ANSWERED'
    STATUS_CANCELLED = 'CANCELLED'

    status = models.CharField(max_length=20, choices=[
        (STATUS_PENDING, 'Pending'),
        (STATUS_ANSWERED, 'Answered'),
        (STATUS_CANCELLED, 'Cancelled'),
    ], default=STATUS_PENDING)

    task_id = models.IntegerField(null=True, blank=True)  # Link to core Task if needed
    original_prompt = models.TextField()
    question = models.TextField()
    user_answer = models.TextField(blank=True, null=True)

    # Store context so the LLM can resume logging after the answer
    context_data = models.JSONField(default=dict)

    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    def mark_answered(self, answer):
        self.user_answer = answer
        self.status = self.STATUS_ANSWERED
        self.answered_at = timezone.now()
        self.save()

    def __str__(self):
        return f"Q: {self.question[:50]}... ({self.status})"
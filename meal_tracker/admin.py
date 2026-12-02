from django.contrib import admin
from .models import Ingredient, Food, FoodComponent, Meal, MealItem, QuestionSession

@admin.register(Ingredient)
class IngredientAdmin(admin.ModelAdmin):
    list_display = ['name', 'calories_per_100g', 'protein_per_100g']
    search_fields = ['name']

class FoodComponentInline(admin.TabularInline):
    model = FoodComponent
    extra = 0

@admin.register(Food)
class FoodAdmin(admin.ModelAdmin):
    list_display = ['name', 'is_pre_purchased']
    search_fields = ['name']
    list_filter = ['is_pre_purchased']

    inlines = [FoodComponentInline]

class MealItemInline(admin.TabularInline):
    model = MealItem
    extra = 0

@admin.register(Meal)
class MealAdmin(admin.ModelAdmin):
    list_display = ['id', 'date', 'created_at']
    date_hierarchy = 'date'
    inlines = [MealItemInline]

@admin.register(QuestionSession)
class QuestionSessionAdmin(admin.ModelAdmin):
    list_display = ['id', 'question', 'status', 'created_at']
    list_filter = ['status']
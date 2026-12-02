
from django.contrib import admin
from .models import Ingredient, Food, FoodComponent, Meal, MealItem, QuestionSession

@admin.register(Ingredient)
class IngredientAdmin(admin.ModelAdmin):
    list_display = ['name', 'calories_per_100g', 'protein_per_100g']
    search_fields = ['name']

@admin.register(Food)
class FoodAdmin(admin.ModelAdmin):
    list_display = ['name', 'is_pre_purchased']
    search_fields = ['name']
    list_filter = ['is_pre_purchased']

class FoodComponentInline(admin.TabularInline):
    model = FoodComponent
    extra = 0

@admin.register(Meal)
class MealAdmin(admin.ModelAdmin):
    list_display = ['id', 'date', 'created_at']
    date_hierarchy = 'date'

class MealItemInline(admin.TabularInline):
    model = MealItem
    extra = 0

@admin.register(QuestionSession)
class QuestionSessionAdmin(admin.ModelAdmin):
    list_display = ['id', 'question', 'status', 'created_at']
    list_filter = ['status']

# Register Meal with inline items
# Note: We can't have two inlines for Meal and MealItem easily if we want separate pages.
# Let's keep Meal simple and view items via the dashboard.
admin.site.register(Meal, MealItemInline)
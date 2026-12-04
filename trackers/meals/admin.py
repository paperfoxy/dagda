from django.contrib import admin

from trackers.meals.models import Dish, Food, Meal, MealItem, RecipeItem


class RecipeItemInline(admin.TabularInline):
    model = RecipeItem
    fk_name = "recipe"
    raw_id_fields = ("food",)
    extra = 0


@admin.register(Food)
class FoodAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "basis",
        "kcal",
        "protein_g",
        "carbs_g",
        "fat_g",
        "is_estimate",
        "is_recipe",
    )
    list_filter = ("is_estimate", "is_recipe", "basis")
    search_fields = ("name",)
    inlines = [RecipeItemInline]


class MealItemInline(admin.TabularInline):
    model = MealItem
    raw_id_fields = ("food", "dish")
    extra = 0


@admin.register(Meal)
class MealAdmin(admin.ModelAdmin):
    list_display = ("date", "meal_type", "time", "source_entry")
    list_filter = ("meal_type",)
    date_hierarchy = "date"
    raw_id_fields = ("source_entry",)
    inlines = [MealItemInline]


class DishItemInline(admin.TabularInline):
    model = MealItem
    fk_name = "dish"
    raw_id_fields = ("food", "meal")
    extra = 0


@admin.register(Dish)
class DishAdmin(admin.ModelAdmin):
    list_display = ("name", "meal", "recipe", "portion")
    search_fields = ("name",)
    raw_id_fields = ("meal", "recipe")
    inlines = [DishItemInline]

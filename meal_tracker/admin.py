from django.contrib import admin

from .models import Ingredient, Food, FoodComponent, Meal, MealItem

admin.site.register(Ingredient)
admin.site.register(Food)
admin.site.register(FoodComponent)
admin.site.register(Meal)
admin.site.register(MealItem)

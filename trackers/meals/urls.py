from django.urls import path

from trackers.meals import views

app_name = "meals"

urlpatterns = [
    path("", views.day_view, name="today"),
    path("day/<str:day>/", views.day_view, name="day"),
    path("meals/new/", views.meal_new, name="meal_new"),
    path("meals/<int:pk>/", views.meal_view, name="meal"),
    path("meals/<int:pk>/edit/", views.meal_edit, name="meal_edit"),
    path("meals/<int:pk>/delete/", views.meal_delete, name="meal_delete"),
    path("foods/", views.food_list, name="food_list"),
    path("foods/new/", views.food_new, name="food_new"),
    path("foods/quick-new/", views.food_quick_new, name="food_quick_new"),
    path("foods/search/", views.food_search, name="food_search"),
    path("foods/<int:pk>/", views.food_view, name="food"),
    path("foods/<int:pk>/edit/", views.food_edit, name="food_edit"),
    path("foods/<int:pk>/delete/", views.food_delete, name="food_delete"),
    path("recipes/", views.recipe_list, name="recipe_list"),
    path("recipes/new/", views.recipe_new, name="recipe_new"),
    path("recipes/<int:pk>/edit/", views.recipe_edit, name="recipe_edit"),
    path("recipes/<int:pk>/rate/", views.recipe_rate, name="recipe_rate"),
    path("recipes/<int:pk>/add-food/", views.recipe_add_food, name="recipe_add_food"),
    path("dishes/<int:pk>/to-recipe/", views.dish_to_recipe, name="dish_to_recipe"),
]

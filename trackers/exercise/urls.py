from django.urls import path

from trackers.exercise import views

app_name = "exercise"

urlpatterns = [
    path("", views.workout_list, name="workout_list"),
    path("workouts/<int:pk>/", views.workout_detail, name="workout_detail"),
    path("workouts/<int:pk>/edit/", views.workout_edit, name="workout_edit"),
    path("workouts/<int:pk>/delete/", views.workout_delete, name="workout_delete"),
    path("import/strong/", views.strong_import, name="strong_import"),
]

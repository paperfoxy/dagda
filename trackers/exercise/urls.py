from django.urls import path

from trackers.exercise import views

app_name = "exercise"

urlpatterns = [
    path("", views.workout_list, name="workout_list"),
    path("workouts/history/", views.workout_history, name="workout_history"),
    path("workouts/<int:pk>/", views.workout_detail, name="workout_detail"),
    path("workouts/<int:pk>/edit/", views.workout_edit, name="workout_edit"),
    path("workouts/<int:pk>/where/", views.workout_where, name="workout_where"),
    path("workouts/<int:pk>/delete/", views.workout_delete, name="workout_delete"),
    path("exercises/", views.exercise_list, name="exercise_list"),
    path("exercises/<int:pk>/", views.exercise_detail, name="exercise_detail"),
    path("import/strong/", views.strong_import, name="strong_import"),
]

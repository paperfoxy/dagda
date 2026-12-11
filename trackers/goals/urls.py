from django.urls import path

from trackers.goals import views

app_name = "goals"
urlpatterns = [
    path("", views.goals_page, name="page"),
    path("set/", views.set_goal, name="set"),
    path("stop/<slug:key>/", views.stop_goal, name="stop"),
    path("rest/", views.rest_day, name="rest"),
    path("use-kcal/", views.use_suggestion, name="use_kcal"),
]

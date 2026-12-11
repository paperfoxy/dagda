from django.urls import path

from trackers.steps import views

app_name = "steps"

urlpatterns = [
    path("", views.day, name="today"),
    path("<str:day>/", views.day, name="day"),
    path("<str:day>/set/", views.set_day, name="set"),
]

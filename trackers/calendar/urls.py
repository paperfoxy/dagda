from django.urls import path

from trackers.calendar import views

app_name = "calendar"

urlpatterns = [
    path("", views.agenda, name="agenda"),
]

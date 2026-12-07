from django.urls import path

from trackers.calendar import views

app_name = "calendar"

urlpatterns = [
    path("", views.agenda, name="agenda"),
    path("sync/", views.sync_now, name="sync_now"),
    path("calendars/add/", views.feed_add, name="feed_add"),
    path("calendars/<int:pk>/toggle/", views.feed_toggle, name="feed_toggle"),
    path("calendars/<int:pk>/delete/", views.feed_delete, name="feed_delete"),
]

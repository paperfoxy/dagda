from django.urls import path

from trackers.calendar import views

app_name = "calendar"

urlpatterns = [
    path("", views.agenda, name="agenda"),
    path("event/<int:pk>/", views.event_detail, name="event"),
    path("event/<int:pk>/edit/", views.event_edit, name="event_edit"),
    path("event/<int:pk>/delete/", views.event_delete, name="event_delete"),
    path("holiday/<str:day>/", views.holiday_toggle, name="holiday"),
    path("categories/", views.category_list, name="categories"),
    path("categories/add/", views.category_add, name="category_add"),
    path("sync/", views.sync_now, name="sync_now"),
    path("calendars/add/", views.feed_add, name="feed_add"),
    path("calendars/<int:pk>/category/", views.feed_category, name="feed_category"),
    path("calendars/<int:pk>/toggle/", views.feed_toggle, name="feed_toggle"),
    path("calendars/<int:pk>/delete/", views.feed_delete, name="feed_delete"),
]

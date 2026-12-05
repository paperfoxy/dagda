from django.urls import path

from trackers.activity import views

app_name = "activity"

urlpatterns = [
    path("", views.activity_list, name="activity_list"),
    path("all/", views.activity_all, name="activity_all"),
    path("<int:pk>/", views.activity_detail, name="activity_detail"),
    path("<int:pk>/edit/", views.activity_edit, name="activity_edit"),
    path("<int:pk>/delete/", views.activity_delete, name="activity_delete"),
]

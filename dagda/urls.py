from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from dagda.security import LoginView

urlpatterns = [
    path("admin/", admin.site.urls),
    path("login/", LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("api/", include("devices.urls")),
    path("gym/", include("trackers.exercise.urls")),
    path("activity/out/", include("trackers.activity.urls")),
    path("meals/", include("trackers.meals.urls")),
    path("", include("journal.urls")),
]

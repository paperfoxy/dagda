from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from dagda.security import LoginView, admin_login
from trackers.activity import views as activity_views
from trackers.weight import views as weight_views

urlpatterns = [
    # Before admin.site.urls, so the admin's login can't skip the lockout.
    path("admin/login/", admin_login),
    path("admin/", admin.site.urls),
    path("login/", LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("api/", include("devices.urls")),
    path("gym/", include("trackers.exercise.urls")),
    path("activity/", activity_views.overview, name="activity_overview"),
    path("activity/out/", include("trackers.activity.urls")),
    path("meals/", include("trackers.meals.urls")),
    path("steps/", include("trackers.steps.urls")),
    path("weight/", include("trackers.weight.urls")),
    path("calendar/", include("trackers.calendar.urls")),
    path("stock/", include("trackers.stock.urls")),
    path("goals/", include("trackers.goals.urls")),
    path("body/", weight_views.body_page, name="body"),
    path("", include("journal.urls")),
]

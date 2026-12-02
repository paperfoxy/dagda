from django.contrib import admin
from django.urls import path, include
from core import views as core_views

urlpatterns = [
    path('admin/', admin.site.urls),
    path("", core_views.dashboard, name="dashboard"),
    path("log/", core_views.agent_input, name="agent_input"),
    path("tasks/<int:task_id>/", core_views.task_detail, name="task_detail"),

    path("meals/", include("meal_tracker.urls")),
]
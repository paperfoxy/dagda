
from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("log/", views.agent_input, name="agent_input"),
    path("tasks/<int:task_id>/", views.task_detail, name="task_detail"),
]
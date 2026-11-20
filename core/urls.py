# core/urls.py
from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("log/", views.agent_input, name="agent_input"),
]

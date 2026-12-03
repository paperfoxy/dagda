from django.urls import path

from journal import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("entries/<int:pk>/", views.entry_detail, name="entry_detail"),
    path("healthz", views.healthz, name="healthz"),
]

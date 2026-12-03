from django.urls import path

from journal import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("entries/<int:pk>/", views.entry_detail, name="entry_detail"),
    path("questions/<int:pk>/answer/", views.answer_question, name="answer_question"),
    path("questions/<int:pk>/dismiss/", views.dismiss_question, name="dismiss_question"),
    path("settings/", views.profile_settings, name="settings"),
    path("healthz", views.healthz, name="healthz"),
]

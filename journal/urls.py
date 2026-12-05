from django.urls import path

from alerts import views as alert_views
from devices import views as device_views
from journal import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("live/", views.dashboard_live, name="dashboard_live"),
    path("queue/", views.queue_live, name="queue_live"),
    path("entries/<int:pk>/", views.entry_detail, name="entry_detail"),
    path("entries/<int:pk>/live/", views.entry_live, name="entry_live"),
    path("entries/<int:pk>/<str:action>/", views.entry_action, name="entry_action"),
    path("tasks/<int:pk>/stop/", views.stop_task, name="stop_task"),
    path("tasks/<int:pk>/restart/", views.restart_task, name="restart_task"),
    path("history/", views.history, name="history"),
    path("questions/<int:pk>/answer/", views.answer_question, name="answer_question"),
    path("questions/<int:pk>/dismiss/", views.dismiss_question, name="dismiss_question"),
    path("bell/", views.bell_state, name="bell_state"),
    path("alerts/read/", views.alerts_read, name="alerts_read"),
    path("settings/", views.profile_settings, name="settings"),
    path("settings/devices/new/", device_views.create, name="device_create"),
    path("settings/devices/<int:pk>/revoke/", device_views.revoke, name="device_revoke"),
    path("settings/alerts/test/", alert_views.send_test, name="alerts_test"),
    path("healthz", views.healthz, name="healthz"),
]

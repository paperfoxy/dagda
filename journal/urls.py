from django.urls import path

from alerts import views as alert_views
from devices import views as device_views
from journal import notes_views, settings_views, views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("live/", views.dashboard_live, name="dashboard_live"),
    path("entries/<int:pk>/", views.entry_detail, name="entry_detail"),
    path("entries/<int:pk>/live/", views.entry_live, name="entry_live"),
    path("entries/<int:pk>/<str:action>/", views.entry_action, name="entry_action"),
    path("tasks/<int:pk>/stop/", views.stop_task, name="stop_task"),
    path("tasks/<int:pk>/restart/", views.restart_task, name="restart_task"),
    path("chat/", views.chat_lines, name="chat"),
    path("history/", views.history, name="history"),
    path("questions/<int:pk>/answer/", views.answer_question, name="answer_question"),
    path("questions/<int:pk>/dismiss/", views.dismiss_question, name="dismiss_question"),
    path("bell/", views.bell_state, name="bell_state"),
    path("alerts/read/", views.alerts_read, name="alerts_read"),
    path("settings/", settings_views.index, name="settings"),
    path("settings/<slug:slug>/", settings_views.section, name="settings_section"),
    path("brigit/log/", views.export_log, name="export_log"),
    path("brigit/memory/", notes_views.memory_edit, name="memory_edit"),
    path("brigit/notes/", notes_views.note_list, name="notes"),
    path("brigit/notes/<int:pk>/", notes_views.note_edit, name="note_edit"),
    path("brigit/notes/<int:pk>/forget/", notes_views.note_forget, name="note_forget"),
    path("brigit/rules/add/", notes_views.rule_add, name="rule_add"),
    path("brigit/rules/<int:pk>/", notes_views.rule_edit, name="rule_edit"),
    path("brigit/rules/<int:pk>/decide/", notes_views.rule_decide, name="rule_decide"),
    path("brigit/rules/<int:pk>/remove/", notes_views.rule_remove, name="rule_remove"),
    path("settings/devices/new/", device_views.create, name="device_create"),
    path("settings/devices/<int:pk>/revoke/", device_views.revoke, name="device_revoke"),
    path("settings/alerts/test/", alert_views.send_test, name="alerts_test"),
    path("healthz", views.healthz, name="healthz"),
]

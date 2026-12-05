from django.urls import path

from devices import api

urlpatterns = [
    path("", api.whoami, name="api_whoami"),
    path("entries", api.post_entry, name="api_entries"),
    path("entries/<int:pk>", api.entry_status, name="api_entry"),
    path("quick/<str:action>", api.run_quick, name="api_quick"),
]

from django.urls import path

from trackers.weight import import_views

app_name = "weight"

urlpatterns = [
    path("import/", import_views.weigh_in_import, name="import"),
]

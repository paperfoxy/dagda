from django.urls import path

from trackers.stock import views

app_name = "stock"

urlpatterns = [
    path("", views.stock_list, name="list"),
]

from django.urls import path

from trackers.stock import views

app_name = "stock"

urlpatterns = [
    path("", views.stock_list, name="list"),
    path("receipts/", views.receipt_new, name="receipt_new"),
    path("shopping/", views.shopping_mock, name="shopping"),
    path("receipts/<int:pk>/", views.receipt_view, name="receipt"),
]

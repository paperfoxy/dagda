from django.urls import path

from trackers.stock import views

app_name = "stock"

urlpatterns = [
    path("", views.stock_list, name="list"),
    path("receipts/", views.receipt_new, name="receipt_new"),
    path("shopping/", views.shopping_list, name="shopping"),
    path("shopping/tick/<str:key>/", views.shopping_tick, name="shopping_tick"),
    path("shopping/cover/", views.shopping_cover, name="shopping_cover"),
    path("shopping/add/", views.shopping_add, name="shopping_add"),
    path("shopping/remove/<int:pk>/", views.shopping_remove, name="shopping_remove"),
    path("shopping/level/<int:pk>/", views.shopping_level, name="shopping_level"),
    path("shopping/finish/", views.shopping_finish, name="shopping_finish"),
    path("receipts/<int:pk>/", views.receipt_view, name="receipt"),
]

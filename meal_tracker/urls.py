
from django.urls import path
from . import views

urlpatterns = [
    path('', views.meal_dashboard, name='meal_dashboard'),
    path('meal/<int:meal_id>/', views.meal_detail, name='meal_detail'),
    path('question/<int:question_id>/', views.answer_question, name='answer_question'),
]
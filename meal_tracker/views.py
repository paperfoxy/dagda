from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.contrib import messages
from .models import Meal, QuestionSession
import json


def meal_dashboard(request):
    today = timezone.localdate()
    meals = Meal.objects.filter(date=today).prefetch_related('items__food__components')

    # Calculate daily totals
    day_totals = {'calories': 0, 'protein': 0, 'fat': 0, 'carbs': 0}
    for meal in meals:
        totals = meal.get_total_macros()
        for k in day_totals:
            day_totals[k] += totals[k]

    # Get pending questions (if any)
    pending_questions = QuestionSession.objects.filter(status='PENDING')

    return render(request, 'meal_tracker/dashboard.html', {
        'meals': meals,
        'day_totals': day_totals,
        'pending_questions': pending_questions
    })


def meal_detail(request, meal_id):
    meal = get_object_or_404(Meal, id=meal_id)
    totals = meal.get_total_macros()
    return render(request, 'meal_tracker/detail.html', {
        'meal': meal,
        'totals': totals
    })


def answer_question(request, question_id):
    session = get_object_or_404(QuestionSession, id=question_id, status='PENDING')

    if request.method == 'POST':
        answer = request.POST.get('answer', '')
        if not answer:
            messages.error(request, "Please provide an answer.")
            return redirect('meal_dashboard')

        session.mark_answered(answer)

        # Here, in a full implementation, we would re-submit a task to the LLM
        # with the original context + the answer to finish the logging.
        # For now, we just mark it as answered.
        # The user can re-type the meal with the correct info if needed,
        # or we can add a "resume" feature.

        messages.success(request, "Answer recorded. Please re-log the meal or check if it was auto-completed.")
        return redirect('meal_dashboard')

    return render(request, 'meal_tracker/answer_question.html', {'session': session})
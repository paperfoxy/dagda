# core/views.py
from django.shortcuts import render, redirect
from django.contrib import messages
from core.llm_client import process_user_input


def dashboard(request):
    return render(request, "core/dashboard.html")


def agent_input(request):
    if request.method == "POST":
        user_text = request.POST.get("input", "").strip()
        if not user_text:
            messages.warning(request, "Please enter a command.")
            return redirect("dashboard")

        result = process_user_input(user_text)

        if result.get("error"):
            messages.error(request, result["error"])
        elif result.get("status") == "success":
            messages.success(request, result.get("message", "Task completed"))
        else:
            messages.info(request, result.get("message", "No action taken."))

    return redirect("dashboard")

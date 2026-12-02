from django.shortcuts import render, redirect
from django.contrib import messages
from core.models import Task
from core.queue import submit_task, start_worker

# Start the background worker when the app loads
start_worker()


def dashboard(request):
    # Get recent tasks for the dashboard
    recent_tasks = Task.objects.all()[:10]
    return render(request, "core/dashboard.html", {"recent_tasks": recent_tasks})


def agent_input(request):
    if request.method == "POST":
        user_text = request.POST.get("input", "").strip()
        if not user_text:
            messages.warning(request, "Please enter a command.")
            return redirect("dashboard")

        # Submit to background queue
        task = submit_task(user_text, max_steps=5)
        messages.success(request, f"Task #{task.id} queued for processing.")

    return redirect("dashboard")


def task_detail(request, task_id):
    task = Task.objects.filter(id=task_id).first()
    if not task:
        messages.error(request, "Task not found.")
        return redirect("dashboard")

    return render(request, "core/task_detail.html", {"task": task})
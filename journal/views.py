from django.contrib import messages
from django.contrib.auth.decorators import login_not_required
from django.db import connection
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from agent.registry import registry
from journal import queue
from journal.forms import EntryForm, ProfileForm
from journal.models import Entry, Profile


@require_http_methods(["GET", "POST"])
def dashboard(request: HttpRequest) -> HttpResponse:
    form = EntryForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        entry = queue.enqueue_entry(form.cleaned_data["text"], user=request.user)
        messages.success(request, "Saved. Dagda is working on it.")
        return redirect(entry)
    entries = Entry.objects.prefetch_related("jobs")[:20]
    return render(request, "journal/dashboard.html", {"form": form, "entries": entries})


@require_GET
def entry_detail(request: HttpRequest, pk: int) -> HttpResponse:
    entry = get_object_or_404(Entry, pk=pk)
    jobs = entry.jobs.prefetch_related("tool_calls", "depends_on")
    return render(
        request,
        "journal/entry_detail.html",
        {
            "entry": entry,
            "analyse_jobs": [j for j in jobs if j.kind == "analyse"],
            "tasks": [j for j in jobs if j.kind == "task"],
            "processing": entry.is_active,
        },
    )


@require_http_methods(["GET", "POST"])
def profile_settings(request: HttpRequest) -> HttpResponse:
    profile, _ = Profile.objects.get_or_create(user=request.user)
    form = ProfileForm(request.POST or None, initial={"body_weight_kg": profile.body_weight_kg})
    if request.method == "POST" and form.is_valid():
        profile.body_weight_kg = form.cleaned_data["body_weight_kg"]
        profile.save()
        messages.success(request, "Settings saved.")
        return redirect("settings")
    return render(
        request,
        "journal/settings.html",
        {"form": form, "trackers": registry.all(), "enabled": registry.enabled()},
    )


@login_not_required
@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    """Unauthenticated liveness check for systemd or a reverse proxy."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return JsonResponse({"status": "ok"})

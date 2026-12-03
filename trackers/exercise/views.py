from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from journal.models import body_weight_kg
from trackers.exercise.calories import annotate_workout
from trackers.exercise.models import Workout
from trackers.exercise.strong import import_strong

SESSION_KEY = "strong_import"
MAX_UPLOAD = 20 * 1024 * 1024


class StrongImportForm(forms.Form):
    csv_file = forms.FileField(label="Strong CSV export")
    weight_unit = forms.ChoiceField(choices=[("kg", "kg"), ("lb", "lb")], initial="kg")
    distance_unit = forms.ChoiceField(
        choices=[("km", "km"), ("mi", "miles"), ("m", "metres")], initial="km"
    )


@require_GET
def workout_list(request):
    workouts = Workout.objects.prefetch_related("exercises__exercise", "exercises__sets")
    page = Paginator(workouts, 25).get_page(request.GET.get("page"))
    weight = body_weight_kg(request.user)
    for workout in page.object_list:
        annotate_workout(workout, weight)
    return render(request, "exercise/workout_list.html", {"page": page, "weight": weight})


@require_GET
def workout_detail(request, pk):
    workout = get_object_or_404(
        Workout.objects.prefetch_related("exercises__exercise", "exercises__sets"), pk=pk
    )
    weight = body_weight_kg(request.user)
    annotate_workout(workout, weight)
    return render(request, "exercise/workout_detail.html", {"workout": workout, "weight": weight})


@require_http_methods(["GET", "POST"])
def strong_import(request):
    if request.method == "POST" and request.POST.get("action") == "confirm":
        pending = request.session.pop(SESSION_KEY, None)
        if not pending:
            messages.error(request, "Nothing to import. Upload the file again.")
            return redirect("exercise:strong_import")
        report = import_strong(
            pending["text"],
            weight_unit=pending["weight_unit"],
            distance_unit=pending["distance_unit"],
        )
        messages.success(request, f"Imported {report.summary}.")
        return redirect("exercise:workout_list")

    form = StrongImportForm(request.POST or None, request.FILES or None)
    report = None
    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["csv_file"]
        if upload.size > MAX_UPLOAD:
            form.add_error("csv_file", "That file is larger than 20 MB.")
        else:
            text = upload.read().decode("utf-8-sig", errors="replace")
            try:
                report = import_strong(
                    text,
                    weight_unit=form.cleaned_data["weight_unit"],
                    distance_unit=form.cleaned_data["distance_unit"],
                    dry_run=True,
                )
            except ValueError as exc:
                form.add_error("csv_file", str(exc))
            else:
                request.session[SESSION_KEY] = {
                    "text": text,
                    "weight_unit": form.cleaned_data["weight_unit"],
                    "distance_unit": form.cleaned_data["distance_unit"],
                }
    return render(request, "exercise/strong_import.html", {"form": form, "report": report})

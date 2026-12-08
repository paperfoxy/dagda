from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.db import transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from dagda import days
from journal.models import body_weight_kg
from trackers.exercise import page
from trackers.exercise.calories import is_cardio
from trackers.exercise.forms import SetFormSet, WorkoutForm
from trackers.exercise.models import ExerciseType, Set, Workout, WorkoutExercise
from trackers.exercise.strong import import_strong

SESSION_KEY = "strong_import"
MAX_UPLOAD = 20 * 1024 * 1024


class StrongImportForm(forms.Form):
    csv_file = forms.FileField(label="Strong CSV export")
    weight_unit = forms.ChoiceField(
        choices=[("kg", "kg"), ("lb", "lb")],
        initial="kg",
        help_text="Only used for older exports that don't name their units.",
    )
    distance_unit = forms.ChoiceField(
        choices=[("km", "km"), ("mi", "miles"), ("m", "metres")],
        initial="km",
        help_text="Only used for older exports that don't name their units.",
    )


@require_GET
def workout_list(request):
    """The exercise page: one week at a time (this week unless ?week= names another)."""
    today = days.today()
    selected = page.week_start(days.parse_day(request.GET.get("week")) or today)
    weight = body_weight_kg(request.user)
    cats = page.categories()
    workouts = page.week_workouts(selected, weight, cats)
    history, more = page.history_page(selected, weight, cats)
    return render(
        request,
        "exercise/workout_list.html",
        {
            "weight": weight,
            "week": selected,
            "week_end": selected + timedelta(days=6),
            "is_this_week": selected == page.week_start(today),
            "strip": page.week_strip(selected, today),
            "heatmap": page.heatmap(today, selected, cats, days.heat_keep(request)),
            "categories": [c for c in cats.values() if c["uses"]],
            "gym": page.gym_tracker(selected),
            "since": page.days_since(today),
            "workouts": workouts,
            "history": history,
            "more_url": _more_url(selected, more),
            "records": page.recent_records(),
            "volume": page.week_volume(workouts),
            "volume_target": page.WEEK_SET_TARGET,
            "progress": page.lift_progress(today),
            "progress_stats": page.PROGRESS_STATS,
        },
    )


def _more_url(selected: date, cursor) -> str | None:
    if cursor is None:
        return None
    query = urlencode({"week": selected.isoformat(), "before": cursor.isoformat()})
    return reverse("exercise:workout_history") + "?" + query


@require_GET
def workout_history(request):
    """The next page of workout cards below the exercise page's list (htmx)."""
    week = days.parse_day(request.GET.get("week"))
    try:
        before = datetime.fromisoformat(request.GET["before"])
    except (KeyError, ValueError):
        before = None
    if week is None or before is None or not days.EARLIEST <= before.date() <= days.LATEST:
        return HttpResponseBadRequest("week and before are required")
    selected = page.week_start(week)
    history, more = page.history_page(
        selected, body_weight_kg(request.user), page.categories(), before
    )
    return render(
        request,
        "exercise/_history.html",
        {"history": history, "week": selected, "more_url": _more_url(selected, more)},
    )


@require_GET
def workout_detail(request, pk):
    get_object_or_404(Workout, pk=pk)
    weight = body_weight_kg(request.user)
    workout = page.workout_detail(pk, weight, page.categories())
    return render(request, "exercise/workout_detail.html", {"workout": workout, "weight": weight})


def _saved_workout(workout: Workout) -> list[tuple[str, str]]:
    """The edit page's side third: the workout as it is saved now (Ben, 8 Dec)."""
    local = timezone.localtime(workout.started_at)
    exercises = list(workout.exercises.all())
    sets = sum(1 for we in exercises for s in we.sets.all() if s.kind != Set.Kind.WARMUP)
    length = workout.duration_seconds
    return [
        ("day", f"{days.day_of(workout.started_at):%a %-d %b}"),
        ("start", f"{local:%H:%M}"),
        ("length", f"{round(length / 60)} min" if length else "–"),
        ("where", "home" if workout.at_home else "gym"),
        ("exercises", str(len(exercises))),
        ("working sets", str(sets)),
    ]


@require_http_methods(["GET", "POST"])
def workout_edit(request, pk):
    workout = get_object_or_404(
        Workout.objects.prefetch_related("exercises__exercise", "exercises__sets"), pk=pk
    )
    data = request.POST if request.method == "POST" else None
    saved = _saved_workout(workout)  # before the form writes onto the instance
    form = WorkoutForm(data, instance=workout)
    blocks = [
        (we, SetFormSet(data, workout_exercise=we, prefix=f"we{we.pk}"))
        for we in workout.exercises.all()
    ]
    for we, _ in blocks:
        # Show the km and min columns only where they are used, to fit a phone.
        we.timed = is_cardio(we.exercise) or any(
            s.distance_m is not None or s.duration_s is not None for s in we.sets.all()
        )
        we.lifted = not is_cardio(we.exercise) or any(
            s.reps is not None or s.weight_kg is not None for s in we.sets.all()
        )
    if request.method == "POST":
        remove = {int(v) for v in request.POST.getlist("remove_exercise") if v.isdigit()}
        kept = [(we, fs) for we, fs in blocks if we.pk not in remove]
        if form.is_valid() and all(fs.is_valid() for _, fs in kept):
            with transaction.atomic():
                form.save()
                for we, fs in blocks:
                    if we.pk in remove:
                        we.delete()
                        continue
                    fs.save()
                    if not Set.objects.filter(workout_exercise=we).exists():
                        we.delete()
                # Query directly: the prefetch cache still holds what was there before.
                if not WorkoutExercise.objects.filter(workout=workout).exists():
                    workout.delete()
                    messages.success(request, "Removed every exercise, so the workout was deleted.")
                    return redirect("exercise:workout_list")
            messages.success(request, "Workout saved.")
            return redirect(workout)
    slot = page.workout_detail(workout.pk, None, page.categories()).cat["slot"]
    return render(
        request,
        "exercise/workout_edit.html",
        {
            "workout": workout,
            "form": form,
            "blocks": blocks,
            "saved": saved,
            "saved_note": (
                "From Strong: importing a Strong export with the same set again puts Strong's "
                "version back."
                if workout.source == "strong"
                else "Saving changes only what you change here."
            ),
            "slot": slot,
            "kinds": Set.Kind.choices,
        },
    )


@require_http_methods(["GET", "POST"])
def workout_delete(request, pk):
    workout = get_object_or_404(Workout, pk=pk)
    if request.method != "POST":
        return redirect(workout)  # deleting is a Delete key that flips to Confirm
    workout.delete()
    messages.success(request, f"Deleted {workout}.")
    return redirect("exercise:workout_list")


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


@require_GET
def exercise_list(request):
    return render(
        request,
        "exercise/exercise_list.html",
        {"groups": page.exercise_cards()},
    )


@require_GET
def exercise_detail(request, pk):
    exercise = get_object_or_404(ExerciseType, pk=pk)
    return render(
        request,
        "exercise/exercise_detail.html",
        {"exercise": exercise, **page.exercise_page(exercise)},
    )

from datetime import timedelta

from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from dagda import days
from journal.models import body_weight_kg
from trackers.activity import pace, page
from trackers.activity.forms import ActivityForm
from trackers.activity.models import Activity

PER_PAGE = 30


@require_GET
def activity_list(request):
    """The Out and about page: one week at a time (this week unless ?week= names another)."""
    today = days.today()
    selected = page.parse_week(request.GET.get("week", ""), today)
    weight = body_weight_kg(request.user)
    return render(
        request,
        "activity/out_page.html",
        {
            "weight": weight,
            "week": selected,
            "week_end": selected + timedelta(days=6),
            "is_this_week": selected == page.week_start(today),
            "strip": page.week_strip(selected, today),
            "heatmap": page.heatmap(today, selected),
            "chart": page.week_chart(selected, today),
            "stats": page.week_stats(selected, today),
            "activities": page.week_activities(selected, weight),
            "families": page.families(),
            "steps": page.week_steps(selected, today),
            "bests": page.bests(),
            "month": page.month_by_kind(today),
        },
    )


@require_GET
def activity_all(request):
    """Every activity, newest first, as one LCD table."""
    pager = Paginator(Activity.objects.all(), PER_PAGE)
    listing = pager.get_page(request.GET.get("page"))
    listing.object_list = page.dress(list(listing.object_list), body_weight_kg(request.user))
    return render(request, "activity/activity_list.html", {"page": listing})


@require_GET
def activity_detail(request, pk):
    activity = get_object_or_404(Activity, pk=pk)
    page.dress([activity], body_weight_kg(request.user))
    best = next((b for b in page.bests() if b["fam"] == activity.fam), None)
    return render(
        request,
        "activity/activity_detail.html",
        {
            "activity": activity,
            "a": activity,
            "usual": pace.compare(activity),
            "best": best,
            "weight": body_weight_kg(request.user),
        },
    )


@require_http_methods(["GET", "POST"])
def activity_edit(request, pk):
    activity = get_object_or_404(Activity, pk=pk)
    page.dress([activity], None)
    form = ActivityForm(request.POST or None, instance=activity)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Activity saved.")
        return redirect(activity)
    return render(request, "activity/activity_edit.html", {"activity": activity, "form": form})


@require_http_methods(["GET", "POST"])
def activity_delete(request, pk):
    activity = get_object_or_404(Activity, pk=pk)
    if request.method != "POST":
        return redirect(activity)  # deleting is a Delete key that flips to Confirm
    activity.delete()
    messages.success(request, f"Deleted {activity.title.lower()}.")
    return redirect("activity:activity_list")


@require_GET
def overview(request):
    """The Activity page: Gym and Out and about together for one week, with daily rings
    (steps, time active, calories burned) and a combined heatmap."""
    from trackers.activity import overview as ov

    today = days.today()
    selected = page.parse_week(request.GET.get("week", ""), today)
    weight = body_weight_kg(request.user)
    rings = ov.day_rings(selected, today, weight)
    focus = next((d for d in rings if d["today"]), rings[-1])
    hm = "c"
    return render(
        request,
        "activity/overview.html",
        {
            "hm": hm,
            "rv": request.GET.get("rv", "") if request.GET.get("rv") in ("a", "b", "c", "b1", "b2", "b3") else "",
            "hmw": request.GET.get("hmw") == "1",
            "weight": weight,
            "week": selected,
            "week_end": selected + timedelta(days=6),
            "is_this_week": selected == page.week_start(today),
            "strip": ov.week_strip(selected, today),
            "heatmap": ov.heatmap(today, selected),
            "rings": rings,
            "focus": focus,
            "readout": ov.readout(focus),
            "split": ov.week_split(rings),
            "items": ov.week_items(selected, weight),
            "steps": page.week_steps(selected, today),
            "gym_cats": [c for c in __import__("trackers.exercise.page", fromlist=["x"]).categories().values() if c["uses"]],
            "families": page.families(),
        },
    )

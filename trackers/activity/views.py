from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from journal.models import body_weight_kg
from trackers.activity.calories import annotate
from trackers.activity.forms import ActivityForm
from trackers.activity.models import Activity

PER_PAGE = 30


@require_GET
def activity_list(request):
    """Every activity, newest first. A plain LCD table until the Activity page is designed."""
    pager = Paginator(Activity.objects.all(), PER_PAGE)
    page = pager.get_page(request.GET.get("page"))
    annotate(page.object_list, body_weight_kg(request.user))
    return render(request, "activity/activity_list.html", {"page": page})


@require_GET
def activity_detail(request, pk):
    activity = get_object_or_404(Activity, pk=pk)
    annotate([activity], body_weight_kg(request.user))
    return render(request, "activity/activity_detail.html", {"activity": activity})


@require_http_methods(["GET", "POST"])
def activity_edit(request, pk):
    activity = get_object_or_404(Activity, pk=pk)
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

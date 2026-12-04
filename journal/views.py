import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_not_required
from django.core.paginator import Paginator
from django.db import connection
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from agent.contract import Tracker, Widget
from agent.registry import registry
from dagda import themes
from dagda.context_processors import back_from
from journal import queue
from journal.forms import EntryForm, ProfileForm
from journal.models import TARGET_FIELDS, Clarification, Entry, Profile

logger = logging.getLogger(__name__)


@require_http_methods(["GET", "POST"])
def dashboard(request: HttpRequest) -> HttpResponse:
    form = EntryForm(request.POST or None)
    if request.method == "POST":
        sent_by_htmx = request.headers.get("HX-Request") == "true"
        if form.is_valid():
            queue.enqueue_entry(form.cleaned_data["text"], user=request.user)
            if sent_by_htmx:
                # The page stays as it is: the log bar clears and the queue shows the job.
                return HttpResponse(status=204, headers={"HX-Trigger": "dagda:logged"})
            messages.success(request, "Saved. Dagda is working on it.")
            return redirect("dashboard")
        if sent_by_htmx:
            return HttpResponse(status=422)
    return render(request, "journal/dashboard.html", {"form": form, **_dashboard_live(request)})


def _dashboard_live(request: HttpRequest) -> dict:
    """The part of the dashboard that changes as Dagda works."""
    jobs = _queue()
    return {
        "questions": queue.open_questions(),
        "widgets": _widgets(request),
        "jobs": jobs,
        "working": any(job.status in queue.WORKING for job in jobs),
    }


@require_GET
def dashboard_live(request: HttpRequest) -> HttpResponse:
    return render(request, "journal/_dashboard_live.html", _dashboard_live(request))


@require_GET
def queue_live(request: HttpRequest) -> HttpResponse:
    """The queue's cards on their own, polled by the dashboard to animate changes."""
    return render(request, "journal/_queue.html", {"jobs": _queue()})


def _queue() -> list:
    """The queue's jobs, each with the tracker it is for (None for analyse jobs)."""
    jobs = queue.queued_jobs()
    for job in jobs:
        job.tracker_info = registry.get(job.tracker) if job.tracker else None
    return jobs


def _widgets(request: HttpRequest) -> list[tuple[Tracker, Widget]]:
    """Each enabled tracker's dashboard card. A tracker whose card fails is left out,
    so one broken tracker can't take the dashboard down."""
    today = timezone.localdate()
    cards = []
    for tracker in registry.enabled():
        try:
            widget = tracker.dashboard_widget(request, today)
        except Exception:
            logger.exception("Dashboard card for %s failed", tracker.slug)
            continue
        if widget is not None:
            cards.append((tracker, widget))
    cards.sort(key=lambda c: c[0].slug != "meals")  # MOCK: meals on the left
    return cards


def _back(request: HttpRequest, clarification: Clarification):
    target = request.POST.get("next") or ""
    if target.startswith("/") and not target.startswith("//"):
        return redirect(target)
    return redirect(clarification.job.entry)


@require_http_methods(["POST"])
def answer_question(request: HttpRequest, pk: int) -> HttpResponse:
    clarification = get_object_or_404(Clarification, pk=pk)
    text = request.POST.get("answer") or request.POST.get("text") or ""
    try:
        queue.answer(clarification, text)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Thanks. Dagda is carrying on.")
    return _back(request, clarification)


@require_http_methods(["POST"])
def dismiss_question(request: HttpRequest, pk: int) -> HttpResponse:
    clarification = get_object_or_404(Clarification, pk=pk)
    try:
        queue.dismiss(clarification)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Question dismissed.")
    return _back(request, clarification)


@require_GET
def entry_detail(request: HttpRequest, pk: int) -> HttpResponse:
    return render(request, "journal/entry_detail.html", _entry_context(pk))


@require_GET
def entry_live(request: HttpRequest, pk: int) -> HttpResponse:
    """The entry page's changing part, polled while Dagda works on it."""
    return render(request, "journal/_entry_live.html", _entry_context(pk))


def _entry_context(pk: int) -> dict:
    entry = get_object_or_404(Entry, pk=pk)
    jobs = entry.jobs.prefetch_related("tool_calls", "depends_on", "clarifications")
    return {
        "entry": entry,
        "analyse_jobs": [j for j in jobs if j.kind == "analyse"],
        "tasks": [j for j in jobs if j.kind == "task"],
        "processing": entry.is_active,
        "records": queue.entry_records(entry),
    }


@require_GET
def history(request: HttpRequest) -> HttpResponse:
    entries = Entry.objects.prefetch_related("jobs")
    page = Paginator(entries, 25).get_page(request.GET.get("page"))
    rows = [
        {
            "entry": entry,
            "records": queue.entry_records(entry),
            "day": timezone.localtime(entry.created_at).date(),
        }
        for entry in page.object_list
    ]
    from_here = "from=history" + (f"&page={page.number}" if page.number > 1 else "")
    return render(
        request, "journal/history.html", {"page": page, "rows": rows, "from_here": from_here}
    )


ACTIONS = {
    "undo": (
        queue.undo,
        "Undo",
        "Removed {n} record{s}. The entry stays in your history.",
    ),
    "rerun": (
        queue.rerun,
        "Re-run",
        "Removed {n} record{s}. Dagda is reading the entry again.",
    ),
}


@require_http_methods(["GET", "POST"])
def entry_action(request: HttpRequest, pk: int, action: str) -> HttpResponse:
    """Undo or re-run an entry: GET shows what will be removed, POST does it."""
    if action not in ACTIONS:
        raise Http404("No such action.")
    entry = get_object_or_404(Entry, pk=pk)
    run, label, done = ACTIONS[action]
    if request.method == "POST":
        try:
            removed = run(entry)
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, done.format(n=removed, s="" if removed == 1 else "s"))
        back = back_from(request)
        return redirect(back.url if back else entry.get_absolute_url())
    return render(
        request,
        "journal/entry_action.html",
        {"entry": entry, "action": action, "label": label, "records": queue.entry_records(entry)},
    )


@require_http_methods(["GET", "POST"])
def profile_settings(request: HttpRequest) -> HttpResponse:
    profile, _ = Profile.objects.get_or_create(user=request.user)
    form = ProfileForm(
        request.POST or None,
        initial={
            "body_weight_kg": profile.body_weight_kg,
            "theme": themes.get(profile.theme).slug,
            **{name: getattr(profile, name) for name in TARGET_FIELDS},
        },
    )
    if request.method == "POST" and form.is_valid():
        profile.body_weight_kg = form.cleaned_data["body_weight_kg"]
        profile.theme = form.cleaned_data["theme"] or profile.theme
        for name in TARGET_FIELDS:
            if form.cleaned_data[name] is not None:  # left blank: keep the current one
                setattr(profile, name, form.cleaned_data[name])
        profile.save()
        messages.success(request, "Settings saved.")
        response = redirect("settings")
        response.set_cookie(
            themes.COOKIE, themes.get(profile.theme).slug, max_age=365 * 24 * 3600, samesite="Lax"
        )
        return response
    return render(
        request,
        "journal/settings.html",
        {
            "form": form,
            "themes": themes.THEMES,
            "trackers": registry.all(),
            "enabled": registry.enabled(),
        },
    )


@login_not_required
@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    """Unauthenticated liveness check for systemd or a reverse proxy."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return JsonResponse({"status": "ok"})

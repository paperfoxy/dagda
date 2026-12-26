import json
import logging
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_not_required
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import Count
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from agent import whole
from agent.contract import Tracker, Widget
from agent.registry import registry
from agent.runner import ASK_USER
from alerts import settings as alert_settings
from dagda import days, themes
from dagda.context_processors import ALERTS_SHOWN, back_from
from dagda.security import access_status, safe_next
from devices import views as device_views
from journal import export, queue
from journal.bell import entries_tab
from journal.forms import EntryForm, ProfileForm
from journal.models import (
    Alert,
    Clarification,
    Conversation,
    Entry,
    Job,
    Note,
    Profile,
)
from trackers.calendar import views as calendar_views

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
    return {
        "widgets": _widgets(request),
        # The Needs doing list is off the dashboard for now (Ben, 11 Dec); Phase 13's
        # board brings it back. _needs_doing() and Tracker.attention stay for that.
        "working": Job.objects.filter(status__in=queue.WORKING).exists(),
    }


@require_GET
def dashboard_live(request: HttpRequest) -> HttpResponse:
    return render(request, "journal/_dashboard_live.html", _dashboard_live(request))


def _widgets(request: HttpRequest) -> list[tuple[Tracker, Widget]]:
    """Each enabled tracker's dashboard card. A tracker whose card fails is left out,
    so one broken tracker can't take the dashboard down. A tracker with
    `dashboard_inside` set nests in that tracker's card (Gym inside Activity)."""
    today = days.today()
    enabled = {t.slug for t in registry.enabled()}
    built: dict[str, tuple[Tracker, Widget]] = {}
    for tracker in registry.enabled():
        try:
            widget = tracker.dashboard_widget(request, today)
        except Exception:
            logger.exception("Dashboard card for %s failed", tracker.slug)
            continue
        if widget is not None:
            built[tracker.slug] = (tracker, widget)
    cards = []
    for slug, (tracker, widget) in built.items():
        parent = tracker.dashboard_inside
        if parent and parent in enabled:
            if parent in built:
                built[parent][1].inner[slug] = widget
            continue
        cards.append((tracker, widget))
    cards.sort(key=lambda card: card[0].dashboard_order)
    return cards


def _needs_doing() -> list:
    """What needs doing, from every enabled tracker (Tracker.attention): a plain list
    under the cards until Phase 13 builds the board. Today's first. A tracker that
    fails is left out, like a broken card."""
    today = days.today()
    found = []
    for tracker in registry.enabled():
        try:
            found += tracker.attention(today)
        except Exception:
            logger.exception("Needs doing for %s failed", tracker.slug)
    try:
        from trackers.goals.progress import attention

        found += attention(today)  # goals off track (Phase 9)
    except Exception:
        logger.exception("Needs doing for goals failed")
    order = {"today": 0, "week": 1, "later": 2}
    return sorted(found, key=lambda a: order.get(a.when, 3))


def _back(request: HttpRequest, clarification: Clarification):
    if request.headers.get("HX-Request"):
        # From the bell's panel: send back the remaining questions; the bell count follows.
        questions = list(
            Clarification.objects.filter(status=Clarification.Status.OPEN).select_related(
                "job__entry"
            )
        )
        response = render(request, "journal/_qpanel_list.html", {"questions": questions})
        response["HX-Trigger"] = json.dumps({"questions-changed": {"count": len(questions)}})
        return response
    target = safe_next(request, request.POST.get("next") or "")
    if target:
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
        if not request.headers.get("HX-Request"):
            left = clarification.job.clarifications.filter(status=Clarification.Status.OPEN).count()
            more = f"Thanks. {left} more about this entry." if left else ""
            messages.success(request, more or "Thanks. Dagda is carrying on.")
    return _back(request, clarification)


@require_http_methods(["POST"])
def dismiss_question(request: HttpRequest, pk: int) -> HttpResponse:
    clarification = get_object_or_404(Clarification, pk=pk)
    try:
        queue.dismiss(clarification)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        if not request.headers.get("HX-Request"):
            messages.success(request, "Question dismissed.")
    return _back(request, clarification)


@require_GET
def entry_detail(request: HttpRequest, pk: int) -> HttpResponse:
    return render(request, "journal/entry_detail.html", _entry_context(pk))


@require_GET
def entry_live(request: HttpRequest, pk: int) -> HttpResponse:
    """The entry page's changing part, polled while Dagda works on it."""
    return render(request, "journal/_entry_live.html", _entry_context(pk))


def _task_events(calls: list, questions: list, llm_errors: list = ()) -> list[dict]:
    """A task's tool calls in order, each question placed after the call that asked it,
    and every failed call to brigit in time order among them; each becomes its own
    sub-card on the entry page (Ben: nothing to expand, each failed call its own card)."""
    events, left = [], list(questions)
    errors = sorted(llm_errors, key=lambda e: (e.created_at, e.id))
    for call in calls:
        while errors and errors[0].created_at <= call.created_at:
            events.append({"kind": "llm_error", "log": errors.pop(0)})
        events.append({"kind": "call", "call": call, "name": call.tool.replace("_", " ")})
        if call.tool == ASK_USER and left:
            events.append({"kind": "question", "q": left.pop(0)})
    events += [{"kind": "llm_error", "log": e} for e in errors]
    events += [{"kind": "question", "q": q} for q in left]
    return events


def _entry_context(pk: int) -> dict:
    entry = get_object_or_404(Entry, pk=pk)
    jobs = list(
        entry.jobs.prefetch_related("tool_calls", "depends_on", "clarifications", "llm_calls")
    )
    records = queue.entry_records(entry)
    tasks = [j for j in jobs if j.kind == "task"]
    for job in jobs:
        tracker = registry.get(job.tracker) if job.tracker else None
        job.icon = tracker.icon if tracker else "brain"
        job.label = tracker.name if tracker else (job.tracker or "brigit").title()
        if job.is_whole and job.trackers:
            job.label = whole.names(job.trackers)
        job.secs = (
            round((job.finished_at - job.started_at).total_seconds())
            if job.started_at and job.finished_at
            else None
        )
        job.calls = list(job.tool_calls.all())
        job.questions = list(job.clarifications.all())
        job.llm_errors = [c for c in job.llm_calls.all() if c.error]
        job.events = _task_events(job.calls, job.questions, job.llm_errors)
    calls = [c for j in jobs for c in j.calls]
    starts = [j.started_at for j in jobs if j.started_at]
    ends = [j.finished_at for j in jobs if j.finished_at]
    return {
        "entry": entry,
        "analyse_jobs": [j for j in jobs if j.kind == "analyse"],
        "tasks": tasks,
        "processing": entry.is_active,
        "restartable": any(j.can_restart for j in tasks),
        "records": records,
        "n_records": sum(len(items) for _, items in records),
        "notes_used": list(entry.notes_used.all()),
        "n_calls": len(calls),
        "n_errors": sum(1 for c in calls if not c.ok),
        "n_questions": sum(len(j.questions) for j in jobs),
        "took": round((max(ends) - min(starts)).total_seconds()) if starts and ends else None,
        **_action_hints(sum(len(items) for _, items in records)),
    }


HISTORY_FILTERS = [
    ("", "All", "list"),
    ("needs_input", "Needs input", "question"),
    ("failed", "Failed", "warning"),
    ("undone", "Undone or cancelled", "arrow-counter-clockwise"),
]
HISTORY_DAYS = 14


def _filter_of(status: str) -> str:
    """Which History filter an entry's status falls under ("" for none)."""
    if status in ("failed", "partial"):
        return "failed"
    if status == "cancelled":
        return "undone"
    return status if status in ("needs_input", "undone") else ""


def _action_hints(n: int) -> dict:
    """The line an Undo or Re-run key shows while it asks to confirm."""
    what = f"{n} record{'s' if n != 1 else ''}"
    return {
        "undo_hint": f"Removes {what}. The entry stays, marked undone.",
        "rerun_hint": f"Removes {what}, then brigit reads it again."
        if n
        else "brigit reads it again from the start.",
    }


def _condensed():
    """The conversations brigit has condensed, or is condensing now (agent.conversation)."""
    found = Conversation.objects.filter(condensing_at__isnull=False)
    found = found.defer("messages", "trackers", "tools", "facts", "told")
    return found.annotate(logs=Count("jobs__entry", distinct=True))


def _happened_at(item):
    return item.condensing_at if isinstance(item, Conversation) else item.created_at


@require_GET
def history(request: HttpRequest) -> HttpResponse:
    """Everything logged, newest first, a day at a time, with what each entry added and
    Undo / Re-run keys that flip to Confirm. Side third: filters and the last two weeks."""
    wanted = request.GET.get("s", "")
    entries = list(Entry.objects.select_related("device").prefetch_related("jobs"))
    counts = {key: 0 for key, _, _ in HISTORY_FILTERS}
    today = days.today()
    chart = {today - timedelta(days=i): {"ok": 0, "bad": 0} for i in range(HISTORY_DAYS)}
    for entry in entries:
        entry.st = entry.status
        entry.bucket = _filter_of(entry.st)
        counts[""] += 1
        if entry.bucket:
            counts[entry.bucket] += 1
        day = days.day_of(entry.created_at)
        if day in chart:
            chart[day]["bad" if entry.bucket else "ok"] += 1
    if wanted in counts and wanted:
        entries = [e for e in entries if e.bucket == wanted]
    else:  # when brigit condensed the conversation has its place among them
        entries = sorted([*entries, *_condensed()], key=_happened_at, reverse=True)
    page = Paginator(entries, 25).get_page(request.GET.get("page"))
    rows = []
    for entry in page.object_list:
        if isinstance(entry, Conversation):
            rows.append({"condensed": entry, "day": days.day_of(entry.condensing_at)})
            continue
        records = queue.entry_records(entry)
        n = sum(len(items) for _, items in records)
        rows.append(
            {
                "entry": entry,
                "records": records,
                "n": n,
                "day": days.day_of(entry.created_at),
                **_action_hints(n),
            }
        )
    keep = f"s={wanted}" if wanted else ""
    from_here = "from=history" + (f"&page={page.number}" if page.number > 1 else "")
    peak = max([d["ok"] + d["bad"] for d in chart.values()] + [1])
    bars = [
        {
            "day": day,
            "ok": d["ok"],
            "bad": d["bad"],
            "h_ok": round(d["ok"] * 100 / peak),
            "h_bad": round(d["bad"] * 100 / peak),
            "today": day == today,
        }
        for day, d in sorted(chart.items())
    ]
    filters = [
        {"key": key, "label": label, "icon": icon, "n": counts[key], "on": key == wanted}
        for key, label, icon in HISTORY_FILTERS
    ]
    return render(
        request,
        "journal/history.html",
        {
            "page": page,
            "rows": rows,
            "from_here": from_here,
            "keep": keep,
            "wanted": wanted,
            "filters": filters,
            "bars": bars,
            "week_total": sum(b["ok"] + b["bad"] for b in bars[-7:]),
        },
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
    "cancel": (
        queue.cancel,
        "Cancel",
        "Entry cancelled. Removed {n} record{s}.",
    ),
}


@require_http_methods(["GET", "POST"])
def entry_action(request: HttpRequest, pk: int, action: str) -> HttpResponse:
    """Undo or re-run an entry. The keys flip to Confirm in place, so a GET only goes
    back to the entry; a POST does it and returns where it came from."""
    if action not in ACTIONS:
        raise Http404("No such action.")
    entry = get_object_or_404(Entry, pk=pk)
    if request.method != "POST":
        return redirect(entry.get_absolute_url())
    run, _label, done = ACTIONS[action]
    try:
        removed = run(entry)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, done.format(n=removed, s="" if removed == 1 else "s"))
    back = back_from(request)
    return redirect(back.url if back else entry.get_absolute_url())


@require_http_methods(["GET", "POST"])
def stop_task(request: HttpRequest, pk: int) -> HttpResponse:
    """Stop one task: what it logged is removed, the rest of its entry carries on."""
    job = get_object_or_404(Job.objects.select_related("entry"), pk=pk)
    entry = job.entry
    if request.method != "POST":
        return redirect(entry.get_absolute_url())
    try:
        removed = queue.stop_task(job)
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        if job.status == Job.Status.RUNNING:
            messages.success(request, "Stopping the task. brigit is being told to drop it.")
        else:
            messages.success(
                request,
                f"Task stopped. Removed {removed} record{'' if removed == 1 else 's'}.",
            )
    back = back_from(request)
    return redirect(back.url if back else entry.get_absolute_url())


@require_http_methods(["GET", "POST"])
def restart_task(request: HttpRequest, pk: int) -> HttpResponse:
    """Run a stopped task again from the start (and any task skipped behind it)."""
    job = get_object_or_404(Job.objects.select_related("entry"), pk=pk)
    if request.method == "POST":
        try:
            queue.restart_task(job)
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Task restarted. Dagda is working on it again.")
    return redirect(job.entry.get_absolute_url())


def _containers():
    from trackers.water.models import Container

    return list(Container.objects.all())


def _save_containers(post) -> list[str]:
    """Settings > Water: each container's measured size, posted as container_<id> (blank
    = not measured yet). Returns error lines, and saves nothing if there are any."""
    from trackers.water.models import Container

    changes, errors = [], []
    for container in Container.objects.all():
        key = f"container_{container.pk}"
        if key not in post:
            continue
        raw = post[key].strip()
        if not raw:
            changes.append((container, None))
            continue
        try:
            ml = int(float(raw))
        except ValueError:
            errors.append(f"{container.name.capitalize()}: enter a size in ml.")
            continue
        if not 20 <= ml <= 5000:
            errors.append(f"{container.name.capitalize()}: between 20 and 5000 ml.")
            continue
        changes.append((container, ml))
    if not errors:
        for container, ml in changes:
            if container.ml != ml:
                container.ml = ml
                container.save(update_fields=["ml"])
    return errors


def _latest_weigh_in(user, profile: Profile) -> dict | None:
    """The newest weigh-in for Settings > You: weight, when, and BMI from the height."""
    from trackers.weight.services import latest

    weigh_in = latest(user)
    if weigh_in is None:
        return None
    return {
        "kg": f"{weigh_in.weight_kg:.1f}",
        "day": weigh_in.day,
        "bmi": weigh_in.bmi(profile.height_cm),
    }


@require_GET
def export_log(request: HttpRequest) -> HttpResponse:
    """brigit's log as a file to download (Settings), to look through real entries."""
    days_back = export.clean_days(request.GET.get("days"))
    text = export.build(days_back, only_flagged="flagged" in request.GET)
    name = f"brigit-log-{days.today():%Y-%m-%d}.md"
    return HttpResponse(
        text,
        content_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


@require_http_methods(["GET", "POST"])
def profile_settings(request: HttpRequest) -> HttpResponse:
    profile, _ = Profile.objects.get_or_create(user=request.user)
    form = ProfileForm(
        request.POST or None,
        initial={
            "height_cm": profile.height_cm,
            "theme": themes.get(profile.theme).slug,
            "day_starts_late": profile.day_starts_late,
        },
    )
    # Both parts are checked before either is saved, so an error saves nothing.
    alert_errors = (
        alert_settings.save(request.POST, commit=False) if request.method == "POST" else []
    )
    container_errors = _save_containers(request.POST) if request.method == "POST" else []
    if request.method == "POST" and form.is_valid() and not alert_errors and not container_errors:
        alert_settings.save(request.POST)
        profile.height_cm = form.cleaned_data["height_cm"]
        profile.theme = form.cleaned_data["theme"] or profile.theme
        profile.day_starts_late = form.cleaned_data["day_starts_late"]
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
            "sections": [
                ("you", "You", "user"),
                ("goals", "Goals", "target"),
                ("water", "Water", "drop"),
                ("look", "Look", "palette"),
                ("alerts", "Alerts", "bell-ringing"),
                ("brigit", "What brigit knows", "brain"),
                ("devices", "Devices", "plugs-connected"),
                ("access", "Outside access", "globe-hemisphere-west"),
                ("calendar", "Calendar sync", "calendar-dots"),
                ("import", "Import", "upload-simple"),
                ("about", "About", "cpu"),
            ],
            "trackers": registry.all(),
            "enabled": registry.enabled(),
            "weigh_in": _latest_weigh_in(request.user, profile),
            "containers": _containers(),
            "notes_count": Note.objects.count(),
            "container_errors": container_errors,
            "alert_errors": alert_errors,
            **alert_settings.context(),
            **device_views.context(request),
            "access": access_status(request),
            "cal": calendar_views.settings_context(),
        },
    )


@login_not_required
@require_GET
def healthz(request: HttpRequest) -> JsonResponse:
    """Unauthenticated liveness check for systemd or a reverse proxy."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
    return JsonResponse({"status": "ok"})


@require_GET
def bell_state(request: HttpRequest) -> JsonResponse:
    """What the bell and its drawer show, polled so a new question, alert or entry turns
    up without a reload: open question ids, unread alerts, the entries' state, and each
    tab's list ready to swap in."""
    questions = list(
        Clarification.objects.filter(status=Clarification.Status.OPEN).select_related("job__entry")
    )
    # Not context_processors.alerts: that would turn this page's pending messages into alerts.
    state = {
        "alert_list": list(Alert.bell()[:ALERTS_SHOWN]),
        "unread_alerts": Alert.bell().filter(read=False).count(),
        "alert_error": Alert.bell().filter(read=False, level=Alert.Level.ERROR).exists(),
    }
    entries = entries_tab()
    return JsonResponse(
        {
            "questions": [q.pk for q in questions],
            "entries": entries["entries_sig"],
            "busy": entries["entries_busy"],
            "running": entries["entries_running"],
            "entries_html": render(
                request, "journal/_qpanel_entries.html", entries
            ).content.decode(),
            "alerts": state["unread_alerts"],
            "error": state["alert_error"],
            "questions_html": render(
                request, "journal/_qpanel_list.html", {"questions": questions}
            ).content.decode(),
            "alerts_html": render(request, "journal/_qpanel_alerts.html", state).content.decode(),
        }
    )


@require_http_methods(["POST"])
def alerts_read(request: HttpRequest) -> HttpResponse:
    """Opening the bell's Alerts tab marks every alert read."""
    Alert.objects.filter(read=False).update(read=True)
    return HttpResponse(status=204)

"""Settings: one page of sections that fold open. /settings/<section>/ is the same page with
that section open, which is where links to a section and the keys inside it lead back to.
You, Look and Alerts save each change as it is made (static/js/dagda.js, [data-autosave]);
a post covers its own section only and saves nothing if any part of it is wrong."""

from __future__ import annotations

from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from agent.registry import registry
from alerts import settings as alert_settings
from dagda import __version__, themes
from dagda.security import access_status
from devices import views as device_views
from journal.forms import BodyForm, ThemeForm
from journal.models import Memory, Note, Profile, Rule
from trackers.calendar import views as calendar_views

SECTIONS = {
    "you": ("You", "user"),
    "look": ("Look", "palette"),
    "alerts": ("Alerts", "bell-ringing"),
    "brigit": ("brigit", "brain"),
    "calendar": ("Calendars", "calendar-dots"),
    "devices": ("Devices", "plugs-connected"),
    "import": ("Import", "upload-simple"),
    "system": ("System", "cpu"),
}
AUTOSAVED = ("you", "look", "alerts")
FIRST = "you"  # open when you come to Settings without naming a section


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _latest_weigh_in(user, profile: Profile) -> dict | None:
    """The newest weigh-in: weight, when, and BMI from the height."""
    from trackers.weight.services import latest

    weigh_in = latest(user)
    if weigh_in is None:
        return None
    return {
        "kg": f"{weigh_in.weight_kg:.1f}",
        "day": weigh_in.day,
        "bmi": weigh_in.bmi(profile.height_cm),
    }


def _containers() -> list:
    from trackers.water.models import Container

    return list(Container.objects.all())


def _save_containers(post, *, commit: bool = True) -> list[str]:
    """Each cup's measured size, posted as container_<id> (blank = not measured yet).
    Returns error lines, and saves nothing if there are any."""
    changes, errors = [], []
    for container in _containers():
        key = f"container_{container.pk}"
        if key not in post:
            continue
        raw = post[key].strip()
        if not raw:
            changes.append((container, None))
            continue
        try:
            ml = int(float(raw))
        except (ValueError, OverflowError):
            errors.append(f"{container.name.capitalize()}: enter a size in ml.")
            continue
        if not 20 <= ml <= 5000:
            errors.append(f"{container.name.capitalize()}: between 20 and 5000 ml.")
            continue
        changes.append((container, ml))
    if commit and not errors:
        for container, ml in changes:
            if container.ml != ml:
                container.ml = ml
                container.save(update_fields=["ml"])
    return errors


def _knows() -> str:
    parts = []
    rules = Rule.objects.filter(state=Rule.State.ON).count()
    if rules or settings.LLM_WHOLE_MESSAGE or settings.LLM_CONVERSATION:
        parts.append(_count(rules, "rule"))
    parts.append(_count(Note.objects.count(), "note"))
    if Memory.objects.exists():
        parts.append("a summary of your conversation")
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def _states(profile: Profile, ctx: dict) -> dict[str, str]:
    """Where each section stands now, shown on its key."""
    you = []
    if weigh_in := ctx["weigh_in"]:
        you.append(f"{weigh_in['kg']} kg")
    if profile.height_cm:
        you.append(f"{profile.height_cm:g} cm")
    you.append("5am days" if profile.day_starts_late else "midnight days")
    cal = ctx["cal"]
    broken = sum(bool(f.last_error) for f in cal["feeds"])
    if cal["error"]:
        cal_state = "Sync failing"
    elif broken:
        cal_state = f"Can't read {_count(broken, 'calendar')}"
    elif not cal["enabled"]:
        cal_state = "Sync not set up"
    elif cal["synced"]:
        cal_state = f"Synced {timezone.localtime(cal['synced']):%H:%M}"
    else:
        cal_state = "Not synced yet"
    return {
        "you": ", ".join(you),
        "look": themes.get(profile.theme).name,
        "alerts": _alert_state(ctx),
        "brigit": ctx["knows"],
        "calendar": cal_state,
        "devices": _count(len(ctx["devices"]), "device"),
        "import": "Strong, weigh-ins",
        "system": f"v{__version__}" + (", needs a fix" if _access_bad(ctx) else ""),
    }


def _alert_state(ctx: dict) -> str:
    if not ctx["ntfy_ready"]:
        return "Phone pushes not set up"
    if not ctx["alert_prefs"].push_on:
        return "Phone pushes off"
    on = sum(t["on"] for _, types in ctx["alert_groups"] for t in types)
    return f"{on} on" + (", quiet hours" if ctx["alert_prefs"].quiet_on else "")


def _access_bad(ctx: dict) -> bool:
    return any(row["ok"] is False for row in ctx["access"])


def _lamps(ctx: dict) -> dict[str, bool]:
    """Sections with something failing, which light a red lamp."""
    cal = ctx["cal"]
    return {
        "calendar": bool(cal["error"]) or any(f.last_error for f in cal["feeds"]),
        "system": _access_bad(ctx),
    }


def _context(request: HttpRequest, profile: Profile) -> dict:
    """What the sections' templates need, all together."""
    return {
        "body_form": BodyForm(
            initial={
                "height_cm": profile.height_cm,
                "day_starts_late": profile.day_starts_late,
            }
        ),
        "weigh_in": _latest_weigh_in(request.user, profile),
        "containers": _containers(),
        "theme_form": ThemeForm(initial={"theme": themes.get(profile.theme).slug}),
        "themes": themes.THEMES,
        **alert_settings.context(),
        "knows": _knows(),
        "cal": calendar_views.settings_context(),
        **device_views.context(request),
        "access": access_status(request),
        "trackers": registry.all(),
        "enabled": registry.enabled(),
    }


def _save(request: HttpRequest, slug: str, profile: Profile) -> tuple[list[str], object]:
    """Save one section's post. Returns problems (nothing is saved if there are any) and
    the form, to show again."""
    if slug == "alerts":
        return alert_settings.save(request.POST), None
    if slug == "look":
        form = ThemeForm(request.POST)
        if form.is_valid():
            profile.theme = form.cleaned_data["theme"]
            profile.save(update_fields=["theme"])
    else:
        form = BodyForm(request.POST)
        errors = _save_containers(request.POST, commit=False)
        if form.is_valid() and not errors:
            _save_containers(request.POST)
            profile.height_cm = form.cleaned_data["height_cm"]
            profile.day_starts_late = form.cleaned_data["day_starts_late"]
            profile.save(update_fields=["height_cm", "day_starts_late"])
        else:
            named = [f"{form[f].label}: {e}" for f, es in form.errors.items() for e in es]
            return named + errors, form
    return [e for es in form.errors.values() for e in es], form


def _state(request: HttpRequest, slug: str, profile: Profile) -> str:
    """The key's line for a section that was just saved."""
    if slug == "alerts":
        return _alert_state(alert_settings.context())
    return _states(profile, _context(request, profile))[slug]


def _page(request, slug: str, profile: Profile, *, named=True, form=None, errors=()):
    ctx = _context(request, profile)
    if form is not None:
        ctx["theme_form" if slug == "look" else "body_form"] = form
    states, lamps = _states(profile, ctx), _lamps(ctx)
    ctx["sections"] = [
        {
            "slug": key,
            "name": name,
            "icon": icon,
            "state": states[key],
            "lamp": lamps.get(key, False),
            "open": key == slug,
            "autosave": {"look": "reload"}.get(key, "stay") if key in AUTOSAVED else "",
            "errors": errors if key == slug else (),
            "partial": "calendar/_settings.html"
            if key == "calendar"
            else f"journal/settings/_{key}.html",
        }
        for key, (name, icon) in SECTIONS.items()
    ]
    ctx["named"] = slug if named else ""
    return render(request, "journal/settings.html", ctx)


@require_GET
def index(request: HttpRequest) -> HttpResponse:
    profile, _ = Profile.objects.get_or_create(user=request.user)
    return _page(request, FIRST, profile, named=False)


@require_http_methods(["GET", "POST"])
def section(request: HttpRequest, slug: str) -> HttpResponse:
    if slug not in SECTIONS:
        raise Http404("No such settings section")
    profile, _ = Profile.objects.get_or_create(user=request.user)
    if request.method == "GET":
        return _page(request, slug, profile)
    if slug not in AUTOSAVED:
        raise Http404("This section saves nothing itself")
    errors, form = _save(request, slug, profile)
    if request.headers.get("X-Autosave"):
        if errors:
            response = JsonResponse({"errors": errors}, status=422)
        else:
            state = _state(request, slug, profile)
            response = JsonResponse({"errors": [], "state": state})
    elif errors:
        response = _page(request, slug, profile, form=form, errors=errors)
    else:
        response = redirect("settings_section", slug)
    if slug == "look" and not errors:
        response.set_cookie(
            themes.COOKIE, themes.get(profile.theme).slug, max_age=365 * 24 * 3600, samesite="Lax"
        )
    return response

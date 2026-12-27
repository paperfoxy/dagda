"""Settings: a list of sections, and one page per section. The sections you change
(You, Look, Alerts) save each change as it is made (static/js/dagda.js, [data-autosave]);
a post covers its own section only and saves nothing if any part of it is wrong."""

from __future__ import annotations

from django.conf import settings
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from agent.registry import registry
from alerts import settings as alert_settings
from dagda import __version__, themes
from dagda.security import access_status
from devices import views as device_views
from devices.models import Device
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
FIRST = "you"  # what a wide screen shows beside the list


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


def _index(request: HttpRequest, profile: Profile) -> list[dict]:
    """The list of sections, each with where it stands now. `lamp` is "bad" or "warn" when
    something in it wants a look."""
    alerts = alert_settings.context()
    on = sum(t["on"] for _, types in alerts["alert_groups"] for t in types)
    if not alerts["ntfy_ready"]:
        alert_state = "Phone pushes not set up"
    elif not alerts["alert_prefs"].push_on:
        alert_state = "Phone pushes off"
    else:
        alert_state = f"{on} on" + (", quiet hours" if alerts["alert_prefs"].quiet_on else "")
    cal = calendar_views.settings_context()
    broken = sum(bool(f.last_error) for f in cal["feeds"])
    if cal["error"]:
        cal_state = "Sync failing"
    elif broken:
        cal_state = f"Can't read {_count(broken, 'calendar')}"
    elif cal["enabled"]:
        cal_state = (
            f"Synced {timezone.localtime(cal['synced']):%H:%M}"
            if cal["synced"]
            else "Not synced yet"
        )
    else:
        cal_state = "Sync not set up"
    access_bad = any(row["ok"] is False for row in access_status(request))
    you = []
    if weigh_in := _latest_weigh_in(request.user, profile):
        you.append(f"{weigh_in['kg']} kg")
    if profile.height_cm:
        you.append(f"{profile.height_cm:g} cm")
    you.append("5am days" if profile.day_starts_late else "midnight days")
    states = {
        "you": ", ".join(you),
        "look": themes.get(profile.theme).name,
        "alerts": alert_state,
        "brigit": _knows(),
        "calendar": cal_state,
        "devices": _count(Device.objects.active().count(), "device"),
        "import": "Strong, weigh-ins",
        "system": f"v{__version__}" + (", needs a fix" if access_bad else ""),
    }
    lamps = {
        "calendar": "bad" if cal["error"] or broken else "",
        "system": "bad" if access_bad else "",
    }
    return [
        {
            "slug": slug,
            "name": name,
            "icon": icon,
            "state": states[slug],
            "lamp": lamps.get(slug, ""),
            "url": reverse("settings_section", args=[slug]),
        }
        for slug, (name, icon) in SECTIONS.items()
    ]


def _context(request: HttpRequest, slug: str, profile: Profile, form=None) -> dict:
    """What one section's template needs."""
    if slug == "you":
        return {
            "form": form
            or BodyForm(
                initial={
                    "height_cm": profile.height_cm,
                    "day_starts_late": profile.day_starts_late,
                }
            ),
            "weigh_in": _latest_weigh_in(request.user, profile),
            "containers": _containers(),
        }
    if slug == "look":
        return {
            "form": form or ThemeForm(initial={"theme": themes.get(profile.theme).slug}),
            "themes": themes.THEMES,
        }
    if slug == "alerts":
        return alert_settings.context()
    if slug == "brigit":
        return {"knows": _knows()}
    if slug == "calendar":
        return {"cal": calendar_views.settings_context()}
    if slug == "devices":
        return device_views.context(request)
    if slug == "system":
        return {
            "access": access_status(request),
            "trackers": registry.all(),
            "enabled": registry.enabled(),
        }
    return {}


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


def _page(request, slug: str, profile: Profile, *, is_index=False, form=None, errors=()):
    name, icon = SECTIONS[slug]
    return render(
        request,
        "journal/settings.html",
        {
            "sections": _index(request, profile),
            "slug": slug,
            "name": name,
            "icon": icon,
            "is_index": is_index,
            "autosaved": slug in AUTOSAVED,
            "errors": errors,
            "partial": "calendar/_settings.html"
            if slug == "calendar"
            else f"journal/settings/_{slug}.html",
            **_context(request, slug, profile, form),
        },
    )


@require_GET
def index(request: HttpRequest) -> HttpResponse:
    """The list. A wide screen shows the first section beside it."""
    profile, _ = Profile.objects.get_or_create(user=request.user)
    return _page(request, FIRST, profile, is_index=True)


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
        response = JsonResponse({"errors": errors}, status=422 if errors else 200)
    elif errors:
        response = _page(request, slug, profile, form=form, errors=errors)
    else:
        response = redirect("settings_section", slug)
    if slug == "look" and not errors:
        response.set_cookie(
            themes.COOKIE, themes.get(profile.theme).slug, max_age=365 * 24 * 3600, samesite="Lax"
        )
    return response

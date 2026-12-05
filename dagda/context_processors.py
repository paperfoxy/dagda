from dataclasses import dataclass

from django.urls import reverse

from agent.registry import registry
from dagda import __version__, themes


def site(request):
    """What every page needs: the version (shown in Settings), the theme, the
    open-questions count and the Dagda menu."""
    context = {"dagda_version": __version__, "theme": themes.get(user_theme(request))}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        from journal.models import Clarification

        questions = Clarification.objects.filter(status=Clarification.Status.OPEN).select_related(
            "job__entry"
        )
        context["open_questions"] = questions.count()
        context["question_list"] = list(questions)
        context.update(alerts(request))
        context["bell_count"] = context["open_questions"] + context["unread_alerts"]
        context["menu"] = menu(request)
        context["account_menu"] = account_menu(request)
        context["back_from"] = back_from(request)
    return context


@dataclass
class Back:
    label: str
    url: str


# Pages you can reach a record from, named by ?from= on the link, so the back link
# returns there instead of the record's usual parent.
BACK_PLACES = {"dashboard": ("Dashboard", "dashboard"), "history": ("History", "history")}


def back_from(request) -> Back | None:
    place = BACK_PLACES.get(request.GET.get("from", ""))
    if place is None:
        return None
    label, url_name = place
    url = reverse(url_name)
    page = request.GET.get("page", "")
    if url_name == "history" and page.isdigit() and page != "1":
        url += f"?page={page}"
    return Back(label, url)


@dataclass
class MenuItem:
    name: str
    url: str
    icon: str  # a Phosphor icon name, e.g. "house"
    current: bool = False


def menu(request) -> list[MenuItem]:
    """The apps behind "Dagda" in the header: the dashboard, then each enabled tracker
    that has pages (Tracker.menu_url)."""
    items = [MenuItem("Dashboard", reverse("dashboard"), "house")]
    for tracker in registry.enabled():
        if tracker.menu_url:
            items.append(MenuItem(tracker.name, reverse(tracker.menu_url), tracker.icon))
    # On a tracker's pages its item is current; elsewhere, the page itself.
    match = getattr(request, "resolver_match", None)
    tracker = registry.get(match.namespace) if match and match.namespace else None
    here = reverse(tracker.menu_url) if tracker and tracker.menu_url else request.path
    for item in items:
        item.current = item.url == here
    return items


def account_menu(request) -> list[MenuItem]:
    """The menu button at the top right: History and Settings (Log out sits under them)."""
    items = [
        MenuItem("History", reverse("history"), "clock-counter-clockwise"),
        MenuItem("Settings", reverse("settings"), "gear-six"),
    ]
    for item in items:
        item.current = item.url == request.path
    return items


def user_theme(request) -> str | None:
    """The person's chosen theme, or the one their browser last used (for the login
    page, before anyone is logged in)."""
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        from journal.models import Profile

        chosen = Profile.objects.filter(user=user).values_list("theme", flat=True).first()
        if chosen:
            return chosen
    return request.COOKIES.get(themes.COOKIE)


ALERTS_KEPT = 30


def alerts(request) -> dict:
    """Confirmations ("Meal saved.") go to the bell's Alerts tab instead of a banner on the
    page; errors still show on the page, next to what went wrong. Kept in the session,
    newest first, last 30."""
    from django.contrib import messages as dj_messages
    from django.utils import timezone

    kept = list(request.session.get("alerts", []))
    page = []
    new = 0
    for m in dj_messages.get_messages(request):
        if m.level >= dj_messages.WARNING:
            page.append(m)
        else:
            kept.insert(0, {"text": str(m), "at": timezone.now().isoformat(), "read": False})
            new += 1
    if new:
        request.session["alerts"] = kept[:ALERTS_KEPT]
    shown = [{**a, "when": timezone.datetime.fromisoformat(a["at"])} for a in kept]
    return {
        "page_messages": page,
        "alert_list": shown,
        "unread_alerts": sum(not a["read"] for a in kept),
        "new_alerts": new,
    }

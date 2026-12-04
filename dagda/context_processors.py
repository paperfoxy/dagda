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

        context["open_questions"] = Clarification.objects.filter(
            status=Clarification.Status.OPEN
        ).count()
        context["menu"] = menu(request)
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
    """The pages behind the Dagda menu: the dashboard and history, each enabled
    tracker that has pages (Tracker.menu_url), then settings."""
    items = [
        MenuItem("Dashboard", reverse("dashboard"), "house"),
        MenuItem("History", reverse("history"), "clock-counter-clockwise"),
    ]
    for tracker in registry.enabled():
        if tracker.menu_url:
            items.append(MenuItem(tracker.name, reverse(tracker.menu_url), tracker.icon))
    items.append(MenuItem("Settings", reverse("settings"), "gear-six"))
    # On a tracker's pages its item is current; elsewhere, the page itself.
    match = getattr(request, "resolver_match", None)
    tracker = registry.get(match.namespace) if match and match.namespace else None
    here = reverse(tracker.menu_url) if tracker and tracker.menu_url else request.path
    for item in items:
        item.current = item.url == here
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

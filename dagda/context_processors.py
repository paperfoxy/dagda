from dataclasses import dataclass

from django.urls import reverse

from agent.registry import registry
from dagda import __version__, themes


def site(request):
    """What every page needs: the version (shown in Settings), the theme, the
    open-questions count and the header's apps."""
    context = {"dagda_version": __version__, "theme": themes.get(user_theme(request))}
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        from journal.bell import entries_tab, questions

        waiting = questions()
        context["open_questions"] = waiting["waiting"]
        context["question_list"] = waiting["questions"]
        context["rule_list"] = waiting["rules"]
        context.update(alerts(request))
        context["bell_count"] = context["open_questions"] + context["unread_alerts"]
        context.update(header_apps(request))
        # The bell's Entries tab; its count is not part of the bell's number (Ben, 8 Dec).
        context.update(entries_tab())
        if request.GET.get("chat"):  # MOCK
            from journal import chat

            context.update(chat.context())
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


# The header bar (Ben, 8 Dec): every app's title in the bar, no dropdown; Dagda sits in
# the middle and opens the dashboard. Order (Ben, 11 Dec): calendar, stock, meals, Dagda,
# activity, gym, out and about, body. Apps not named here go on the right, after these.
HEADER_LEFT = ("Calendar", "Stock", "Meals")
HEADER_RIGHT = ("Activity", "Gym", "Out and about", "Body")


def apps(request) -> list[MenuItem]:
    """Every app with pages: the Activity and Body pages, then each enabled tracker that
    has pages (Tracker.menu_url). The one you're on is current."""
    items = []
    # The Activity page sits over Gym and Out and about (Ben, 5 Dec).
    if registry.get("activity") in registry.enabled():
        items.append(MenuItem("Activity", reverse("activity_overview"), "heartbeat"))
    # The Body page shows weight, sleep and water together (Ben, 6 Dec).
    if any(registry.get(s) in registry.enabled() for s in ("weight", "sleep", "water")):
        items.append(MenuItem("Body", reverse("body"), "person"))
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


def header_apps(request) -> dict:
    """The apps either side of Dagda in the header, plus whether this is the dashboard."""
    items = apps(request)
    by_name = {item.name: item for item in items}
    left = [by_name[n] for n in HEADER_LEFT if n in by_name]
    right = [by_name[n] for n in HEADER_RIGHT if n in by_name]
    right += [item for item in items if item not in left and item not in right]
    for item in items:
        item.name = item.name.replace(" and ", " & ")
    on_dashboard = request.path == reverse("dashboard")
    return {"apps_left": left, "apps_right": right, "on_dashboard": on_dashboard}


def account_menu(request) -> list[MenuItem]:
    """The menu button at the top right: History, Goals and Settings (Log out sits under
    them)."""
    items = [
        MenuItem("History", reverse("history"), "clock-counter-clockwise"),
        MenuItem("Goals", reverse("goals:page"), "target"),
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


ALERTS_SHOWN = 30


def alerts(request) -> dict:
    """Confirmations ("Meal saved.") go to the bell drawer's Alerts tab instead of a banner
    on the page; errors still show on the page, next to what went wrong. The worker adds
    its own (a failed task). Newest first, last 30 shown."""
    from django.contrib import messages as dj_messages

    from journal.models import Alert

    page = []
    new = 0
    for m in dj_messages.get_messages(request):
        if m.level >= dj_messages.WARNING:
            page.append(m)
        else:
            Alert.objects.create(text=str(m)[:300])
            new += 1
    return {
        "page_messages": page,
        "alert_list": list(Alert.bell()[:ALERTS_SHOWN]),
        "unread_alerts": Alert.bell().filter(read=False).count(),
        "new_alerts": new,
        "alert_error": Alert.bell().filter(read=False, level=Alert.Level.ERROR).exists(),
    }

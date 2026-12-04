from agent.registry import registry
from dagda import __version__, themes


def version(request):
    """The system version, and on a tracker's pages that tracker's version."""
    context = {"dagda_version": __version__}
    match = getattr(request, "resolver_match", None)
    tracker = registry.get(match.namespace) if match and match.namespace else None
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        from journal.models import Clarification

        context["open_questions"] = Clarification.objects.filter(
            status=Clarification.Status.OPEN
        ).count()
    context["theme"] = themes.get(user_theme(request))
    if tracker is not None:
        context["app_name"] = tracker.name
        context["app_version"] = tracker.version
    return context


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

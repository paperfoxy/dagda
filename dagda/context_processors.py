from agent.registry import registry
from dagda import __version__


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
    if tracker is not None:
        context["app_name"] = tracker.name
        context["app_version"] = tracker.version
    return context

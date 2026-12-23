"""Dagda's own alert types, next to the ones trackers declare.

Ben (5 Dec): "brigit has a question" is on at launch; every other type can push to ntfy
but starts off. Add more here, or in a tracker's alert_types(), and they appear in
Settings → Alerts.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

from agent.contract import AlertEvent, AlertParam, AlertType

LLM_DOWN_KEY = "alerts:llm-down-since"


def llm_failed(now: datetime) -> None:
    """The worker couldn't reach brigit. Remembers when the outage began."""
    cache.add(LLM_DOWN_KEY, now.isoformat(), timeout=None)


def llm_ok() -> None:
    cache.delete(LLM_DOWN_KEY)


def _brigit_down(now: datetime, params: dict[str, int]) -> list[AlertEvent]:
    since = cache.get(LLM_DOWN_KEY)
    if not since:
        return []
    began = datetime.fromisoformat(since)
    if now - began < timedelta(minutes=params.get("minutes", 15)):
        return []
    return [
        AlertEvent(
            f"brigit has been unreachable since {timezone.localtime(began):%H:%M}; "
            "entries are waiting.",
            dedupe=since,
            error=True,
        )
    ]


def _stuck(now: datetime, params: dict[str, int]) -> list[AlertEvent]:
    """Entries still waiting long after they were typed (the worker may be stopped)."""
    from journal.models import Job

    cutoff = now - timedelta(minutes=params.get("minutes", 30))
    # Waiting since it last went back in the queue (made, unblocked, answered, restarted,
    # or its retry time came round), not since it was first made.
    waiting = (
        Job.objects.filter(status=Job.Status.QUEUED)
        .filter(Q(available_at__isnull=True, updated_at__lte=cutoff) | Q(available_at__lte=cutoff))
        .select_related("entry")
        .order_by("id")
    )
    first = waiting.first()
    if first is None:
        return []
    count = waiting.values("entry").distinct().count()
    return [
        AlertEvent(
            f"{count} entr{'y has' if count == 1 else 'ies have'} waited over "
            f"{params.get('minutes', 30)} minutes. Is the worker running?",
            url=first.entry.get_absolute_url(),
            dedupe=f"stuck{first.pk}",
            error=True,
        )
    ]


def _question_waiting(now: datetime, params: dict[str, int]) -> list[AlertEvent]:
    from journal.models import Clarification

    cutoff = now - timedelta(minutes=params.get("minutes", 2))
    waiting = Clarification.objects.filter(
        status=Clarification.Status.OPEN, created_at__lte=cutoff
    ).select_related("job__entry")
    # Questions asked together are one alert, and answering one of them isn't news.
    together: dict[tuple[int, str], list] = {}
    for q in waiting:
        together.setdefault((q.job_id, q.tool_call_id), []).append(q)
    events = []
    for (job, call), questions in together.items():
        more = f" (and {len(questions) - 1} more)" if len(questions) > 1 else ""
        first = Clarification.objects.filter(job=job, tool_call_id=call).order_by("id").first()
        events.append(
            AlertEvent(
                f"brigit asks: {questions[0].question[:200]}{more}",
                url=questions[0].job.entry.get_absolute_url(),
                dedupe=f"q{first.pk}",
                in_bell=False,  # Ben: the question is already in the bell's Questions tab
            )
        )
    return events


QUESTION = AlertType(
    "question",
    "brigit has a question",
    "A question about an entry is still waiting for an answer.",
    params=[AlertParam("minutes", "After", 2, "min", 0, 240)],
    check=_question_waiting,
)
TASK_FAILED = AlertType(
    "task_failed",
    "A task failed",
    "brigit couldn't finish part of an entry. (It always shows in the bell.)",
    default_on=False,
)
BRIGIT_DOWN = AlertType(
    "brigit_down",
    "brigit unreachable",
    "The worker can't reach the LLM server while entries wait.",
    default_on=False,
    params=[AlertParam("minutes", "After", 15, "min", 1, 720)],
    check=_brigit_down,
)
STUCK = AlertType(
    "stuck",
    "Entries stuck in the queue",
    "Entries haven't been picked up for a while, e.g. the worker has stopped.",
    default_on=False,
    params=[AlertParam("minutes", "After", 30, "min", 5, 1440)],
    check=_stuck,
)
CORE_TYPES = [QUESTION, TASK_FAILED, BRIGIT_DOWN, STUCK]

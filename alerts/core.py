"""Dagda's own alert types, next to the ones trackers declare.

Ben's pick at launch (5 Dec): only "brigit has a question". Add more here, or in a
tracker's alert_types(), and they appear in Settings → Alerts.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from agent.contract import AlertEvent, AlertParam, AlertType


def _question_waiting(now: datetime, params: dict[str, int]) -> list[AlertEvent]:
    from journal.models import Clarification

    cutoff = now - timedelta(minutes=params.get("minutes", 2))
    waiting = Clarification.objects.filter(
        status=Clarification.Status.OPEN, created_at__lte=cutoff
    ).select_related("job__entry")
    return [
        AlertEvent(
            f"brigit asks: {q.question[:200]}",
            url=q.job.entry.get_absolute_url(),
            dedupe=f"q{q.pk}",
        )
        for q in waiting
    ]


QUESTION = AlertType(
    "question",
    "brigit has a question",
    "A question about an entry is still waiting for an answer.",
    params=[AlertParam("minutes", "After", 2, "min", 0, 240)],
    check=_question_waiting,
)
CORE_TYPES = [QUESTION]

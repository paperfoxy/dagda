"""The watch's "other workout" sessions (Ben, 6 Dec). They are often wrong, so one that
lines up with a Gym workout or an activity already logged is dropped. The rest wait as
UnknownSession and the question drawer asks what it was as soon as it is found (Ben,
6 Dec): pick a kind, type one, or "Not a workout". If a Strong import or a typed
workout covers it before it is answered, it joins that workout and the tick dismisses
the question (Ben, 7 Dec: his weight machines come through as "other workout"). The answer
is handled here, without brigit, and keeps the watch's times."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from dagda.days import day_of
from trackers.activity.models import Activity, UnknownSession, normalise_kind

ASK_WITHIN = timedelta(days=3)  # older ones are dropped without asking
NOT_A_WORKOUT = "Not a workout"
REF = "local:activity:unknown:"  # Clarification.tool_call_id of these questions
CHOICES = ("walk", "run", "bike ride")


def lines_up(start: datetime, end: datetime) -> bool:
    """Whether a Gym workout or an activity already covers this time."""
    from trackers.activity.pieces import end_of
    from trackers.exercise.watch import during_workout

    if during_workout(start, end) is not None:
        return True
    for a in Activity.objects.filter(
        started_at__lt=end, started_at__gte=start - timedelta(hours=6)
    ).prefetch_related("parts"):
        if a.started_at < end and start < end_of(a):
            return True
    return False


def to_workout(s: UnknownSession) -> bool:
    """Put an "other workout" on the Gym workout it fits, if one was logged after it
    came in (a Strong import, say). Ben, 7 Dec: that is his weight machines."""
    from trackers.exercise.models import WatchSession
    from trackers.exercise.watch import OTHER_AT_GYM, during_workout

    workout = during_workout(s.started_at, s.ended_at)
    if workout is None:
        return False
    WatchSession.objects.update_or_create(
        external_key=s.external_key,
        defaults={
            "kind": OTHER_AT_GYM,
            "started_at": s.started_at,
            "ended_at": s.ended_at,
            "distance_m": s.distance_m,
            "workout": workout,
        },
    )
    s.done = True
    s.save(update_fields=["done"])
    return True


def save(key: str, start: datetime, end: datetime, metres: float | None, user) -> bool:
    """Keep an "other workout" and ask about it now (an old one is just dropped).
    Returns whether it is new."""
    row, created = UnknownSession.objects.get_or_create(
        external_key=key,
        defaults={"started_at": start, "ended_at": end, "distance_m": metres, "user": user},
    )
    if created:
        now = timezone.now()
        if row.ended_at < now - ASK_WITHIN:
            row.done = True
            row.save(update_fields=["done"])
        else:
            _ask(row, now)
    return created


def _choices() -> list[str]:
    from trackers.activity.services import known_kinds

    kinds = list(dict.fromkeys([*CHOICES, *known_kinds()]))
    kinds = [k for k in kinds if k not in ("workout", "activity")][:5]
    return [k[:1].upper() + k[1:] for k in kinds] + [NOT_A_WORKOUT]


def _question(s: UnknownSession) -> str:
    start, end = timezone.localtime(s.started_at), timezone.localtime(s.ended_at)
    km = f", {s.distance_m / 1000:.1f} km" if s.distance_m else ""
    return (
        f'Your watch logged an "other workout" on {day_of(start):%a %-d %b}, '
        f"{start:%H:%M} to {end:%H:%M} ({round(s.seconds / 60)} min{km}). What were you doing?"
    )


def _ask(s: UnknownSession, now: datetime) -> None:
    from journal.models import Clarification, Entry, Job

    with transaction.atomic():
        entry = Entry.objects.create(text=_question(s), source=Entry.Source.WATCH, user=s.user)
        job = Job.objects.create(
            entry=entry,
            kind=Job.Kind.TASK,
            tracker="activity",
            mode=Job.Mode.CHANGE,
            instruction="What was the watch's other workout?",
            status=Job.Status.NEEDS_INPUT,
            started_at=now,
        )
        s.asked = Clarification.objects.create(
            job=job, question=_question(s), choices=_choices(), tool_call_id=f"{REF}{s.pk}"
        )
        s.save(update_fields=["asked"])


def join_recent(now: datetime) -> None:
    """The periodic pass also joins watch walks of the last few days."""
    from trackers.activity.pieces import join

    for pk in (
        Activity.objects.filter(started_at__gte=now - ASK_WITHIN, source=Activity.Source.DEVICE)
        .order_by("started_at")
        .values_list("pk", flat=True)
    ):
        a = Activity.objects.filter(pk=pk).first()
        if a is not None:
            join(a)


def tick(now: datetime) -> int:
    """Drop the ones that now line up with something, ask about the rest. Returns how
    many questions were asked."""
    from journal import queue

    asked = 0
    for s in UnknownSession.objects.filter(done=False).select_related("asked"):
        if to_workout(s):
            if s.asked and s.asked.status == "open":
                queue.dismiss(s.asked, now)
            continue
        if lines_up(s.started_at, s.ended_at):
            if s.asked and s.asked.status == "open":
                queue.dismiss(s.asked, now)
            s.done = True
            s.save(update_fields=["done"])
            continue
        if s.asked_id:
            continue
        if s.ended_at < now - ASK_WITHIN:
            s.done = True
            s.save(update_fields=["done"])
            continue
        _ask(s, now)
        asked += 1
    return asked


def answer(clarification, text: str) -> str:
    """Log it as what Ben said, with the watch's times; "Not a workout" drops it."""
    from trackers.activity.pieces import join

    s = UnknownSession.objects.filter(asked=clarification).first()
    if s is None:
        return "That watch session has gone."
    s.done = True
    s.save(update_fields=["done"])
    if text.strip().casefold() == NOT_A_WORKOUT.casefold():
        return "Not logged: not a workout."
    kind = normalise_kind(text) or "activity"
    a = Activity.objects.create(
        kind=kind,
        started_at=s.started_at,
        duration_s=s.seconds,
        distance_m=round(s.distance_m) if s.distance_m else None,
        source=Activity.Source.DEVICE,
        source_entry=clarification.job.entry,
        source_job=clarification.job,
        external_key=s.external_key,
        user=s.user,
    )
    join(a)
    return f"Logged a {kind} from the watch's times ({round(s.seconds / 60)} min)."


def forget(keys: list[str]) -> int:
    from journal import queue

    removed = 0
    for s in UnknownSession.objects.filter(external_key__in=keys).select_related("asked"):
        if s.asked and s.asked.status == "open":
            queue.dismiss(s.asked)
        s.delete()
        removed += 1
    return removed

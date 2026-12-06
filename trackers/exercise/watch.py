"""Gym sessions from the watch (Health Connect, through POST /api/health).

Ben records gym visits on his watch as stationary bike or weight machines (6 Dec). A
session joins the workout logged around that time. With none, a bare "From watch"
workout is made at once, so a workout typed afterwards joins it (find_open_session).
If it still has nothing in it a few hours later, brigit is asked to find out what was
done: an entry is queued that names the session, and the Gym task asks the questions."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db import transaction
from django.utils import timezone

from dagda.days import day_of
from trackers.exercise.models import Source, WatchSession, Workout

NEAR = timedelta(minutes=90)  # a workout starting this close to the session is the same visit
ASK_AFTER = timedelta(hours=3)  # time to type the workout before brigit asks
ASK_WITHIN = timedelta(days=3)  # older sessions are left alone
BARE = "From watch"


GUESS = timedelta(minutes=60)  # a workout's length when it has none
EDGE = timedelta(minutes=10)


STAYS_OUT = ("walk", "hike")  # Ben, 6 Dec: no treadmill walks, so never the gym's


def stays_out(name: str) -> bool:
    """Walks and hikes are always Out and about's, even next to a gym workout."""
    from trackers.activity.page import family

    return family(name) in STAYS_OUT


def during_workout(start: datetime, end: datetime) -> Workout | None:
    """The gym workout this session overlaps, if any. Ben's watch can file indoor cycling
    at the gym as a bike ride (6 Dec); a session inside a gym workout is the gym's,
    whatever type the watch gave it. Its own watch sessions count as the workout too."""
    near = Workout.objects.filter(
        started_at__lt=end + EDGE, started_at__gt=start - timedelta(hours=6)
    ).prefetch_related("watch_sessions")
    for w in near:
        w_end = w.started_at + (
            timedelta(seconds=w.duration_seconds) if w.duration_seconds else GUESS
        )
        for s in w.watch_sessions.all():
            w_end = max(w_end, s.ended_at)
        if w.started_at - EDGE < end and start < w_end + EDGE:
            return w
    return None


def _match(start: datetime, end: datetime) -> Workout | None:
    day = day_of(start)
    near = Workout.objects.filter(started_at__gte=start - NEAR, started_at__lte=end + NEAR)
    near = [w for w in near if day_of(w.started_at) == day]
    return min(near, key=lambda w: abs((w.started_at - start).total_seconds()), default=None)


def save_health(records: list[dict], user) -> int:
    """HC Webhook `exercise` sessions done at the gym: gym types, and any other type
    that overlaps a gym workout. The rest are Out and about's."""
    from agent import health

    saved = 0
    for r in records:
        _code, name, place = health.exercise_type(r)
        try:
            start, end = health.when(r, "start_time"), health.when(r, "end_time")
        except health.BadRecord:
            continue
        if end <= start:
            continue
        if place != health.GYM:
            if stays_out(name) or during_workout(start, end) is None:
                continue  # Out and about's
            name = "indoor " + name if name in ("bike ride", "run") else name
        avg = health.number(r, "avg_heart_rate_bpm", required=False)
        top = health.number(r, "max_heart_rate_bpm", required=False)
        steps = health.number(r, "steps", required=False)
        session, _ = WatchSession.objects.update_or_create(
            external_key=health.key(r, f"hc:exercise:{start.isoformat()}"),
            defaults={
                "kind": name,
                "started_at": start,
                "ended_at": end,
                "distance_m": health.number(r, "distance_meters", required=False),
                "steps": int(steps) if steps else None,
                "avg_hr": round(avg) if avg else None,
                "max_hr": round(top) if top else None,
            },
        )
        if session.workout_id is None:
            session.workout = _match(start, end) or Workout.objects.create(
                name=f"{BARE}: {name}",
                started_at=start,
                duration_seconds=int((end - start).total_seconds()),
                source=Source.TYPED,
                user=user,
            )
            session.save(update_fields=["workout"])
        _stretch_bare(session.workout)
        saved += 1
    return saved


def _stretch_bare(workout: Workout) -> None:
    """A bare workout spans all its watch sessions (bike, then weights)."""
    if not workout.name.startswith(BARE):
        return
    sessions = list(workout.watch_sessions.all())
    if not sessions:
        return
    start = min(s.started_at for s in sessions)
    end = max(s.ended_at for s in sessions)
    workout.started_at = start
    workout.duration_seconds = int((end - start).total_seconds())
    workout.save(update_fields=["started_at", "duration_seconds"])


def forget_health(ids: list[str]) -> int:
    """A session deleted from Health Connect goes, and so does a bare workout it made
    that nothing was ever added to."""
    from agent import health

    removed = 0
    for session in WatchSession.objects.filter(external_key__in=health.keys(ids)):
        workout = session.workout
        session.delete()
        removed += 1
        if (
            workout
            and workout.name.startswith(BARE)
            and not workout.watch_sessions.exists()
            and not workout.exercises.exists()
        ):
            workout.delete()
    return removed


def _question(sessions: list[WatchSession]) -> str:
    sessions = sorted(sessions, key=lambda s: s.started_at)
    start = timezone.localtime(sessions[0].started_at)
    end = timezone.localtime(max(s.ended_at for s in sessions))
    kinds = " and ".join(dict.fromkeys(s.kind for s in sessions))
    minutes = round((end - start).total_seconds() / 60)
    return (
        f"My watch recorded a gym session on {day_of(start):%a %-d %b}: {kinds}, from "
        f"{start:%H:%M} to {end:%H:%M} ({minutes} min). I haven't logged what I did. "
        "Ask me what I did and add it to that workout."
    )


def ask_unexplained(now: datetime) -> int:
    """Queue one entry per bare watch workout still empty a few hours on. Returns how many."""
    from journal import queue
    from journal.models import Entry

    waiting = WatchSession.objects.filter(
        asked__isnull=True,
        workout__isnull=False,
        ended_at__lte=now - ASK_AFTER,
        ended_at__gte=now - ASK_WITHIN,
    ).select_related("workout")
    by_workout: dict[int, list[WatchSession]] = {}
    for s in waiting:
        if not s.workout.exercises.exists():
            by_workout.setdefault(s.workout_id, []).append(s)
    for sessions in by_workout.values():
        with transaction.atomic():
            entry = queue.enqueue_entry(
                _question(sessions), source=Entry.Source.WATCH, user=sessions[0].workout.user
            )
            WatchSession.objects.filter(pk__in=[s.pk for s in sessions]).update(asked=entry)
    return len(by_workout)

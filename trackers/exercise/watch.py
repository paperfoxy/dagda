"""Gym sessions and the watch (Health Connect, through POST /api/health).

Ben, 6 Dec: a Gym workout only ever comes from a Strong CSV import or from typing it
(brigit, or the edit pages). The watch never makes one. Every watch exercise session
lands in Out and about first. When a Gym workout exists, or is added later, a watch
session whose time fits it is taken out of Out and about and put on the workout
(claim). One that fits no workout stays in Out and about. Walks and hikes never join a
workout. The watch's "other workout" type joins a workout it fits as "weights" (Ben, 7 Dec:
Samsung Health files his weight machines that way); elsewhere it is often wrong, so
Out and about drops it or asks what it was (trackers.activity.unknown). A periodic pass
(claim_recent, the tracker's tick) redoes the matching for the last few days."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db import transaction

from trackers.exercise.models import WatchSession, Workout

GUESS = timedelta(minutes=60)  # a workout's length when it has none
EDGE = timedelta(minutes=10)  # how far a watch session may sit outside the workout


STAYS_OUT = ("walk", "hike")  # Ben, 6 Dec: no treadmill walks, so never the gym's


def stays_out(name: str) -> bool:
    """Walks and hikes are always Out and about's, even next to a gym workout."""
    from trackers.activity.page import family

    return family(name) in STAYS_OUT


OTHER_AT_GYM = "weights"  # an "other workout" during a gym visit (Ben, 7 Dec)


def other_name(record: dict) -> str:
    """What to call an "other workout" on a Gym workout: the title the watch gave it,
    else "weights" (Ben records gym visits as stationary bike plus weight machines)."""
    title = record.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip().lower()[:80]
    return OTHER_AT_GYM


def gym_name(name: str) -> str:
    """The watch files indoor cycling at the gym as a bike ride (6 Dec)."""
    return "indoor " + name if name in ("bike ride", "run") else name


def out_name(name: str) -> str:
    return name.removeprefix("indoor ")


def window(workout: Workout) -> tuple[datetime, datetime]:
    """When the workout ran: its own times, stretched over watch sessions already on it."""
    end = workout.started_at + (
        timedelta(seconds=workout.duration_seconds) if workout.duration_seconds else GUESS
    )
    start = workout.started_at
    for s in workout.watch_sessions.all():
        start, end = min(start, s.started_at), max(end, s.ended_at)
    return start, end


def fits(workout: Workout, start: datetime, end: datetime) -> bool:
    w_start, w_end = window(workout)
    return w_start - EDGE < end and start < w_end + EDGE


def during_workout(start: datetime, end: datetime) -> Workout | None:
    """The gym workout this session overlaps, if any."""
    near = Workout.objects.filter(
        started_at__lt=end + EDGE, started_at__gt=start - timedelta(hours=6)
    ).prefetch_related("watch_sessions")
    for w in near:
        if fits(w, start, end):
            return w
    return None


def save_health(records: list[dict], user) -> int:
    """HC Webhook `exercise` sessions that fit a Gym workout already logged. The rest
    are Out and about's (trackers.activity.services.save_health)."""
    from agent import health
    from trackers.activity.models import Activity

    saved = 0
    for r in records:
        if health.skip_exercise(r):
            continue
        code, name, _place = health.exercise_type(r)
        if code in health.OTHER_TYPES:
            # Ben, 7 Dec: Samsung Health files his "weight machines" as an "other
            # workout", so one that fits a Gym workout joins it. The rest are Out and
            # about's to ask about (trackers.activity.unknown).
            name = other_name(r)
        try:
            start, end = health.when(r, "start_time"), health.when(r, "end_time")
        except health.BadRecord:
            continue
        if end <= start or stays_out(name):
            continue
        key = health.key(r, f"hc:exercise:{start.isoformat()}")
        session = WatchSession.objects.filter(external_key=key).first()
        workout = session.workout if session and session.workout_id else None
        workout = workout or during_workout(start, end)
        if workout is None:
            continue  # Out and about's
        steps = health.number(r, "steps", required=False)
        WatchSession.objects.update_or_create(
            external_key=key,
            defaults={
                "kind": gym_name(name),
                "started_at": start,
                "ended_at": end,
                "distance_m": health.number(r, "distance_meters", required=False),
                "origin": health.origin(r),
                "steps": int(steps) if steps else None,
                "workout": workout,
            },
        )
        Activity.objects.filter(external_key=key, source=Activity.Source.DEVICE).delete()
        saved += 1
    return saved


def claim(workout: Workout) -> int:
    """Take the watch sessions that fit this workout out of Out and about and put them
    on it. Called whenever a Gym workout is saved. Returns how many moved."""
    from trackers.activity.models import Activity

    start, end = window(workout)
    found = Activity.objects.filter(
        source=Activity.Source.DEVICE,
        external_key__isnull=False,
        started_at__lt=end + EDGE,
        started_at__gt=start - timedelta(hours=6),
    )
    moved = 0
    for a in found:
        a_end = a.started_at + timedelta(seconds=a.duration_s or 0)
        if stays_out(a.kind) or not (start - EDGE < a_end and a.started_at < end + EDGE):
            continue
        with transaction.atomic():
            WatchSession.objects.update_or_create(
                external_key=a.external_key,
                defaults={
                    "kind": gym_name(a.kind),
                    "started_at": a.started_at,
                    "ended_at": a_end,
                    "distance_m": a.distance_m,
                    "workout": workout,
                },
            )
            a.delete()
        moved += 1
    return moved


RECENT = timedelta(days=3)


def claim_recent(now: datetime) -> int:
    """The periodic pass (Ben, 6 Dec): every workout of the last few days takes any
    watch session that fits it, whatever order things arrived in."""
    moved = 0
    for w in Workout.objects.filter(started_at__gte=now - RECENT).prefetch_related(
        "watch_sessions"
    ):
        moved += claim(w)
    return moved


def release(sessions) -> int:
    """Watch sessions whose workout is going back to Out and about."""
    from trackers.activity.models import Activity, UnknownSession

    moved = 0
    for s in list(sessions):
        if s.kind == OTHER_AT_GYM:
            # the watch's "other workout": without the workout it is unknown again, so it
            # goes back to the what-was-it question, never to Out and about (review 5)
            UnknownSession.objects.update_or_create(
                external_key=s.external_key,
                defaults={
                    "started_at": s.started_at,
                    "ended_at": s.ended_at,
                    "distance_m": s.distance_m,
                    "user": s.workout.user if s.workout_id else None,
                    "done": False,
                    "asked": None,
                },
            )
            s.delete()
            moved += 1
            continue
        Activity.objects.update_or_create(
            external_key=s.external_key,
            defaults={
                "kind": out_name(s.kind),
                "started_at": s.started_at,
                "duration_s": int((s.ended_at - s.started_at).total_seconds()),
                "duration_estimated": False,
                "distance_m": round(s.distance_m) if s.distance_m else None,
                "distance_estimated": False,
                "source": Activity.Source.DEVICE,
                "user": s.workout.user if s.workout_id else None,
            },
        )
        s.delete()
        moved += 1
    return moved


def forget_health(ids: list[str]) -> int:
    """A session deleted from Health Connect goes from its workout."""
    from agent import health

    removed, _ = WatchSession.objects.filter(external_key__in=health.keys(ids)).delete()
    return removed

"""Plain functions for reading and writing activities. Tools and views go through these."""

from __future__ import annotations

from datetime import date, timedelta

from django.db.models import Count
from django.utils import timezone

from dagda.days import bounds, day_of, day_start
from trackers.activity.models import Activity, ActivityPart, UnknownSession, normalise_kind


def describe(activity: Activity) -> str:
    """One line for brigit and the history page: "Walk on Sat 05 Dec, 14:10, 45 min, 3.2 km"."""
    when = timezone.localtime(activity.started_at)
    parts = [f"{activity.title} on {day_of(when):%a %d %b}, {when:%H:%M}"]
    if activity.minutes:
        parts.append(f"{'~' if activity.duration_estimated else ''}{activity.minutes} min")
    if activity.km:
        parts.append(f"{'~' if activity.distance_estimated else ''}{activity.km:g} km")
    if activity.effort:
        parts.append(activity.effort)
    text = ", ".join(parts)
    return f"{text} ({activity.notes})" if activity.notes else text


def known_kinds(limit: int = 30) -> list[str]:
    rows = Activity.objects.values("kind").annotate(n=Count("id")).order_by("-n", "kind")
    return [r["kind"] for r in rows[:limit]]


def recent(
    today: date, days: int = 14, kind: str | None = None, on: date | None = None
) -> list[Activity]:
    if on is not None:
        start, end = bounds(on)
        qs = Activity.objects.filter(started_at__gte=start, started_at__lt=end)
    else:
        qs = Activity.objects.filter(started_at__gte=day_start(today - timedelta(days=days - 1)))
    for word in normalise_kind(kind or "").split():
        qs = qs.filter(kind__contains=word)
    return list(qs.order_by("-started_at")[:40])


def undo_entry(entry) -> int:
    removed, _ = Activity.objects.filter(source_entry=entry).delete()
    return removed


def undo_job(job) -> int:
    removed, _ = Activity.objects.filter(source_job=job).delete()
    return removed


def claim_records(entry, job) -> None:
    Activity.objects.filter(source_entry=entry, source_job__isnull=True).update(source_job=job)


# -- Health Connect ---------------------------------------------------------------------

SAME_OUTING = timedelta(minutes=60)  # a typed walk this close to the watch's is the same


def save_health(records: list[dict], user) -> int:
    """HC Webhook `exercise` sessions (walks, runs, rides, and gym types that fit no Gym
    workout), auto-detected or started on the watch. Keyed by Health Connect id. A typed
    activity of the same family that started within the hour is taken over: the watch's
    time and distance replace what was typed or estimated (synced data takes precedence).
    A walk the watch broke into pieces is joined back up (pieces.join). An "other
    workout" is dropped if it lines up with something, else kept to ask about."""
    from agent import health
    from trackers.activity import pieces, unknown
    from trackers.activity.page import family
    from trackers.exercise.models import WatchSession
    from trackers.exercise.watch import during_workout, stays_out

    saved = 0
    for r in records:
        if health.skip_exercise(r):
            continue  # e.g. Strong's copy of a gym workout
        code, name, _place = health.exercise_type(r)
        try:
            start, end = health.when(r, "start_time"), health.when(r, "end_time")
        except health.BadRecord:
            continue
        if end <= start:
            continue
        key = health.key(r, f"hc:exercise:{start.isoformat()}")
        metres = health.number(r, "distance_meters", required=False)
        if code in health.OTHER_TYPES:
            known = UnknownSession.objects.filter(external_key=key).exists()
            if not known and not unknown.lines_up(start, end):
                unknown.save(key, start, end, metres, user)
                saved += 1
            continue
        if WatchSession.objects.filter(external_key=key, workout__isnull=False).exists():
            continue  # already on a Gym workout
        if not stays_out(name) and during_workout(start, end) is not None:
            continue  # fits a Gym workout: the Gym tracker takes it (never a walk)
        part = ActivityPart.objects.filter(external_key=key).select_related("activity").first()
        if part is not None:
            part.started_at, part.ended_at, part.distance_m = start, end, metres
            part.save()
            pieces.recompute(part.activity)
            pieces.join(part.activity)
            saved += 1
            continue
        fields = {
            "started_at": start,
            "duration_s": int((end - start).total_seconds()),
            "duration_estimated": False,
        }
        if metres:
            fields.update(distance_m=round(metres), distance_estimated=False)
        row = Activity.objects.filter(external_key=key).first()
        if row is None:
            row = (
                Activity.objects.filter(
                    external_key__isnull=True,
                    started_at__gte=start - SAME_OUTING,
                    started_at__lte=start + SAME_OUTING,
                )
                .order_by("started_at")
                .first()
            )
            if row is not None and family(row.kind) != family(name):
                row = None
            elif row is not None and family(name) == "other" and row.kind != name:
                row = None  # "weights" from the watch is not a typed bubble football
        if row is None:
            row = Activity(kind=name, source=Activity.Source.DEVICE, user=user)
        for field, value in fields.items():
            setattr(row, field, value)
        row.external_key = key
        row.save()
        pieces.join(row)
        saved += 1
    return saved


def forget_health(ids: list[str]) -> int:
    """Remove watch activities deleted from Health Connect. A typed one the watch took
    over stays; it just loses the link. A piece of a joined walk leaves the walk."""
    from agent import health
    from trackers.activity import pieces, unknown

    keys = health.keys(ids)
    removed = unknown.forget(keys)
    for part in ActivityPart.objects.filter(external_key__in=keys).select_related("activity"):
        a = part.activity
        part.delete()
        removed += 1
        if not a.parts.exists():
            if a.source == Activity.Source.DEVICE:
                a.delete()
            else:
                Activity.objects.filter(pk=a.pk).update(external_key=None)
        else:
            pieces.recompute(a)
    gone, _ = Activity.objects.filter(external_key__in=keys, source=Activity.Source.DEVICE).delete()
    Activity.objects.filter(external_key__in=keys).update(external_key=None)
    return removed + gone

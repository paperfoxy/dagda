"""A walk the watch broke into pieces (Ben, 6 Dec): it pauses and restarts, so three
20-minute walks inside two hours come in as three sessions. Watch walks (and hikes)
closer than JOIN_GAP are joined into one activity whose parts show walk / rest / walk.
Its time is the moving time, so pace and calories stay right; its span runs from the
first part's start to the last part's end."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db import transaction

from trackers.activity.models import Activity, ActivityPart

JOIN_GAP = timedelta(minutes=30)  # a rest longer than this is a separate outing
JOINS = ("walk", "hike")  # the families joined; Gym never pulls these in


def end_of(a: Activity) -> datetime:
    parts = list(a.parts.all())
    if parts:
        return max(p.ended_at for p in parts)
    return a.started_at + timedelta(seconds=a.duration_s or 0)


def _joinable(a: Activity) -> bool:
    from trackers.activity.page import family

    # Device only: a typed one (or one an answer made) keeps its own undo.
    return (
        a.source == Activity.Source.DEVICE
        and a.source_entry_id is None
        and a.external_key is not None
        and family(a.kind) in JOINS
    )


def _as_part(a: Activity, target: Activity) -> None:
    ActivityPart.objects.update_or_create(
        external_key=a.external_key,
        defaults={
            "activity": target,
            "started_at": a.started_at,
            "ended_at": a.started_at + timedelta(seconds=a.duration_s or 0),
            "distance_m": a.distance_m,
        },
    )


def recompute(a: Activity) -> None:
    """Start, moving time and distance from the parts."""
    parts = list(ActivityPart.objects.filter(activity=a))
    if not parts:
        return
    a.started_at = min(p.started_at for p in parts)
    a.duration_s = sum(p.seconds for p in parts)
    a.duration_estimated = False
    metres = [p.distance_m for p in parts if p.distance_m]
    a.distance_m = round(sum(metres)) if metres else None
    a.distance_estimated = False
    if a.external_key not in {p.external_key for p in parts}:
        a.external_key = parts[0].external_key
    a.save()


def join(a: Activity) -> Activity:
    """Join `a` with watch walks of the same family that sit within JOIN_GAP of it.
    Returns the activity that holds them all (the earliest)."""
    from trackers.activity.page import family

    if not _joinable(a):
        return a
    fam = family(a.kind)
    while True:
        start, end = a.started_at, end_of(a)
        near = [
            b
            for b in Activity.objects.filter(
                source=Activity.Source.DEVICE,
                source_entry__isnull=True,
                external_key__isnull=False,
                started_at__lte=end + JOIN_GAP,
                started_at__gte=start - timedelta(hours=6),
            )
            .exclude(pk=a.pk)
            .prefetch_related("parts")
            if family(b.kind) == fam and end_of(b) >= start - JOIN_GAP
        ]
        if not near:
            return a
        group = sorted([a, *near], key=lambda x: x.started_at)
        target, rest = group[0], group[1:]
        with transaction.atomic():
            if not ActivityPart.objects.filter(activity=target).exists():
                _as_part(target, target)
            for b in rest:
                ActivityPart.objects.filter(activity=b).update(activity=target)
                if not ActivityPart.objects.filter(
                    activity=target, external_key=b.external_key
                ).exists():
                    _as_part(b, target)
                b.delete()
            recompute(target)
        a = Activity.objects.get(pk=target.pk)


def rests(a: Activity) -> list[dict]:
    """The detail page's walk / rest rows and timeline (empty for one piece)."""
    parts = list(a.parts.all())
    if len(parts) < 2:
        return []
    start, end = parts[0].started_at, max(p.ended_at for p in parts)
    span = max((end - start).total_seconds(), 1)

    def row(kind, s, e):
        return {
            "kind": kind,
            "start": s,
            "end": e,
            "minutes": round((e - s).total_seconds() / 60),
            "left": round((s - start).total_seconds() / span * 100, 2),
            "width": round((e - s).total_seconds() / span * 100, 2),
        }

    rows = []
    for i, p in enumerate(parts):
        if i and p.started_at > parts[i - 1].ended_at:
            rows.append(row("rest", parts[i - 1].ended_at, p.started_at))
        rows.append(row(a.kind, p.started_at, p.ended_at))
    return rows

"""Helpers for reading Health Connect records sent by the HC Webhook app.

Record shapes: https://github.com/mcnaveen/health-connect-webhook/blob/main/docs/webhook.md
Times are ISO-8601 with an offset (or Z). Raw records carry metadata.id, the Health
Connect record id, which is kept as external_key "hc:<id>" so a resend or an edit
updates the same row and a deletion finds it."""

from __future__ import annotations

from datetime import UTC, datetime

from django.utils import timezone


class BadRecord(ValueError):
    """A record missing a field or holding the wrong type; it is skipped."""


def when(record: dict, field: str) -> datetime:
    value = record.get(field)
    if not isinstance(value, str):
        raise BadRecord(f"{field} is missing")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise BadRecord(f"{field} is not a time") from exc
    if timezone.is_naive(moment):
        moment = moment.replace(tzinfo=UTC)  # the docs promise an offset; read none as UTC
    return moment


def number(record: dict, field: str, required: bool = True) -> float | None:
    value = record.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        if required:
            raise BadRecord(f"{field} is missing")
        return None
    return float(value)


def key(record: dict, fallback: str = "") -> str | None:
    """'hc:<Health Connect id>', or the fallback (for bucketed records, which have none)."""
    meta = record.get("metadata")
    rid = meta.get("id") if isinstance(meta, dict) else None
    if isinstance(rid, str) and rid:
        return f"hc:{rid}"[:200]
    return fallback[:200] or None


def origin(record: dict) -> str:
    """The package name of the app that wrote the record, or ""."""
    meta = record.get("metadata")
    value = meta.get("data_origin") if isinstance(meta, dict) else None
    return str(value)[:120] if value else ""


# Apps whose exercise sessions Dagda already has another way: Strong writes each
# workout to Health Connect as one long session, but workouts come in from its CSV
# import (Ben, 6 Dec: a "weights" session spanning the whole visit sat over the watch's).
SKIP_EXERCISE_FROM = ("strong",)


# Ben, 6 Dec: the watch's "other workout" sessions are often wrong. One that fits a Gym
# workout joins it as "weights" (Ben, 7 Dec: his weight machines); one on an activity
# is dropped; Out and about asks about the rest.
OTHER_TYPES = (0,)


def skip_exercise(record: dict) -> bool:
    """Exercise records Dagda never imports: other apps' copies."""
    app = origin(record).lower()
    return any(s in app for s in SKIP_EXERCISE_FROM)


def keys(ids: list[str]) -> list[str]:
    return [f"hc:{i}"[:200] for i in ids]


# Health Connect exercise types (ExerciseSessionRecord.EXERCISE_TYPE_*; HC Webhook sends
# the number as a string) -> (Dagda name, where it belongs). "gym" sessions join a Gym
# type; "out" ones are done away from it. Ben records gym visits on his watch as
# stationary bike or weight machines (6 Dec). Every session lands in Out and about
# first and moves onto a Gym workout only when one fits its time (trackers.exercise.watch).
GYM, OUT = "gym", "out"
EXERCISE_TYPES: dict[int, tuple[str, str]] = {
    9: ("stationary bike", GYM),
    10: ("boot camp", GYM),
    13: ("calisthenics", GYM),
    25: ("elliptical", GYM),
    26: ("exercise class", GYM),
    36: ("HIIT", GYM),
    48: ("pilates", GYM),
    54: ("rowing machine", GYM),
    57: ("treadmill run", GYM),
    69: ("stair machine", GYM),
    70: ("strength training", GYM),
    71: ("stretching", GYM),
    81: ("weights", GYM),
    83: ("yoga", GYM),
    2: ("badminton", OUT),
    5: ("basketball", OUT),
    8: ("bike ride", OUT),
    11: ("boxing", OUT),
    16: ("dancing", OUT),
    32: ("golf", OUT),
    37: ("hike", OUT),
    44: ("martial arts", OUT),
    46: ("paddling", OUT),
    51: ("climb", OUT),
    53: ("rowing", OUT),
    55: ("rugby", OUT),
    56: ("run", OUT),
    61: ("skiing", OUT),
    64: ("football", OUT),
    66: ("squash", OUT),
    68: ("stair climb", OUT),
    73: ("open water swim", OUT),
    74: ("swim", OUT),
    75: ("table tennis", OUT),
    76: ("tennis", OUT),
    79: ("walk", OUT),
    # "Other workout": see OTHER_TYPES.
    0: ("workout", OUT),
}


def exercise_type(record: dict) -> tuple[int, str, str]:
    """(code, name, "gym" | "out") of an exercise record."""
    raw = record.get("type")
    try:
        code = int(raw)
    except (TypeError, ValueError):
        code = -1
    name, place = EXERCISE_TYPES.get(code, ("", OUT))
    title = record.get("title")
    if not name:
        name = str(title or raw or "activity").replace("_", " ").lower()[:80]
    return code, name, place

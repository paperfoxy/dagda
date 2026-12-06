"""Helpers for reading Health Connect records sent by the HC Webhook app.

Record shapes: https://github.com/mcnaveen/health-connect-webhook/blob/main/docs/webhook.md
Times are ISO-8601 with an offset (or Z). Raw records carry metadata.id, the Health
Connect record id, which is kept as external_key "hc:<id>" so a resend or an edit
updates the same row and a deletion finds it."""

from __future__ import annotations

from datetime import datetime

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
        moment = timezone.make_aware(moment, timezone.utc)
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


def keys(ids: list[str]) -> list[str]:
    return [f"hc:{i}"[:200] for i in ids]

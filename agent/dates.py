"""Turn the date words the model uses into real dates."""

from __future__ import annotations

from datetime import date, timedelta

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def resolve_date(value: str | None, today: date) -> date:
    """Accept "today", "yesterday", a weekday name (most recent, not in the future)
    or an ISO date. Raises ValueError for anything else."""
    if value is None or not str(value).strip():
        return today
    text = str(value).strip().lower()
    if text == "today":
        return today
    if text == "yesterday":
        return today - timedelta(days=1)
    if text.startswith("last "):
        text = text[5:]
    if text in WEEKDAYS:
        back = (today.weekday() - WEEKDAYS.index(text)) % 7
        return today - timedelta(days=back)
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f"Unrecognised date {value!r}: use today, yesterday, a weekday or YYYY-MM-DD."
        ) from exc
    if parsed > today:
        raise ValueError(f"{parsed.isoformat()} is in the future.")
    return parsed

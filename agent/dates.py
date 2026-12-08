"""Turn the date words the model uses into real dates."""

from __future__ import annotations

import re
from datetime import date, timedelta

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
# Short forms typed on a phone (review 5): "sat", "thurs", "weds".
_WEEKDAY_SHORT = {
    "mon": 0, "tue": 1, "tues": 1, "wed": 2, "weds": 2, "thu": 3, "thur": 3, "thurs": 3,
    "fri": 4, "sat": 5, "sun": 6,
}  # fmt: skip


def weekday_word(word: str) -> str | None:
    """The full weekday name for a short form or a small typo ("weds", "wenesday",
    "thrusday"), or None if the word isn't a weekday."""
    from difflib import get_close_matches

    word = word.strip(".").lower()
    if word in WEEKDAYS:
        return word
    if word in _WEEKDAY_SHORT:
        return WEEKDAYS[_WEEKDAY_SHORT[word]]
    if len(word) >= 6:
        close = get_close_matches(word, WEEKDAYS, n=1, cutoff=0.75)
        if close:
            return close[0]
    return None


def _weekdays_spelled_out(text: str) -> str:
    """The text with every weekday word in full ("next weds" is "next wednesday")."""
    return " ".join(weekday_word(w) or w for w in text.split())


def resolve_date(value: str | None, today: date) -> date:
    """Accept "today", "yesterday", a weekday name (most recent, not in the future)
    or an ISO date. Raises ValueError for anything else."""
    if value is None or not str(value).strip():
        return today
    text = _weekdays_spelled_out(str(value).strip().lower())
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


# -- Forward dates (the calendar) -------------------------------------------------------

MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
_NUMBERS = {"a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}

FUTURE_DATE_WORDS = (
    "the person's own words: today, tomorrow, a weekday (the coming one), next <weekday>, "
    "this <weekday>, <weekday> week, in 3 days, in 2 weeks, the 14th, 14 Jan, or YYYY-MM-DD; "
    "yesterday or last <weekday> for one already past"
)


class AmbiguousDate(ValueError):
    """The words fit more than one date (Ben, 7 Dec: "next Tuesday" is asked about).
    `choices` are the dates it could be, soonest first."""

    def __init__(self, message: str, choices: list[date]):
        super().__init__(message)
        self.choices = choices


def _month(word: str) -> int | None:
    word = word.strip(".").lower()
    if len(word) < 3:
        return None
    for i, name in enumerate(MONTHS):
        if name.startswith(word):
            return i + 1
    return None


def _on_or_after(today: date, month: int, day: int, year: int | None) -> date:
    if year is not None:
        return date(year, month, day)
    found = date(today.year, month, day) if _real(today.year, month, day) else None
    if found is None or found < today:
        year = today.year + 1
        while not _real(year, month, day):  # 29 Feb
            year += 1
        found = date(year, month, day)
    return found


def _real(year: int, month: int, day: int) -> bool:
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


def _coming(today: date, weekday: int, *, include_today: bool) -> date:
    ahead = (weekday - today.weekday()) % 7
    if ahead == 0 and not include_today:
        ahead = 7
    return today + timedelta(days=ahead)


def resolve_event_date(value: str | None, today: date) -> date:
    """A date for the calendar, which mostly looks forward: a weekday is the coming one
    (today counts), "next <weekday>" raises AmbiguousDate with both readings, "the 14th"
    is the next 14th. "yesterday" and "last <weekday>" still look back, for events that
    already happened. Raises ValueError for words it doesn't know."""
    if value is None or not str(value).strip():
        return today
    text = _weekdays_spelled_out(" ".join(str(value).strip().lower().replace(",", " ").split()))
    if text in ("today", "tonight", "this evening", "this morning", "this afternoon"):
        return today
    if text in ("tomorrow", "tmrw", "tomorrow night", "tomorrow morning"):
        return today + timedelta(days=1)
    if text in ("day after tomorrow", "the day after tomorrow"):
        return today + timedelta(days=2)
    if text == "yesterday" or text.startswith("last "):
        return resolve_date(text, today)
    for prefix in ("this coming ", "this ", "coming ", "on "):
        if text.startswith(prefix) and text[len(prefix) :] in WEEKDAYS:
            return _coming(today, WEEKDAYS.index(text[len(prefix) :]), include_today=True)
    if text in WEEKDAYS:
        return _coming(today, WEEKDAYS.index(text), include_today=True)
    # British "Friday week" / "a week on Friday": the Friday after the coming one
    match = re.fullmatch(r"(\w+) week|a week (?:on |on the )?(\w+)", text)
    if match and (match.group(1) or match.group(2)) in WEEKDAYS:
        day = WEEKDAYS.index(match.group(1) or match.group(2))
        return _coming(today, day, include_today=True) + timedelta(days=7)
    if text.startswith("next ") and text[5:] in WEEKDAYS:
        first = _coming(today, WEEKDAYS.index(text[5:]), include_today=False)
        choices = [first, first + timedelta(days=7)]
        raise AmbiguousDate(
            f'"{value}" could be {choices[0]:%a %d %b} or {choices[1]:%a %d %b}.', choices
        )
    if text in ("next week", "next month", "this week", "at the weekend", "weekend"):
        raise ValueError(f'"{value}" is not one day. Ask which day.')
    match = re.fullmatch(r"in (\w+) (day|days|week|weeks|fortnight)", text) or re.fullmatch(
        r"in a (fortnight)", text
    )
    if match:
        if match.group(1) == "fortnight":
            return today + timedelta(days=14)
        word = match.group(1)
        n = int(word) if word.isdigit() else _NUMBERS.get(word)
        unit = match.group(2)
        if n is not None:
            days = {"day": 1, "days": 1, "week": 7, "weeks": 7, "fortnight": 14}[unit] * n
            return today + timedelta(days=days)
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    # "the 14th", "14th", "14"
    match = re.fullmatch(r"(?:the )?(\d{1,2})(?:st|nd|rd|th)?", text)
    if match:
        day = int(match.group(1))
        month, year = today.month, today.year
        for _ in range(13):
            if _real(year, month, day) and date(year, month, day) >= today:
                return date(year, month, day)
            month, year = (1, year + 1) if month == 12 else (month + 1, year)
    # "14 Jan", "14th of January 2027", "Jan 14", "January 14th"
    match = re.fullmatch(
        r"(?:the )?(\d{1,2})(?:st|nd|rd|th)?(?: of)? ([a-z.]+)(?: (\d{4}))?", text
    ) or re.fullmatch(r"([a-z.]+) (\d{1,2})(?:st|nd|rd|th)?(?: (\d{4}))?", text)
    if match:
        a, b, year = match.groups()
        day, word = (int(a), b) if a.isdigit() else (int(b), a)
        month = _month(word)
        if month and _real(year and int(year) or 2028, month, day):
            return _on_or_after(today, month, day, int(year) if year else None)
    # UK style 14/1 or 14/01/2027
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?", text)
    if match:
        day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
        if year and len(year) == 2:
            year = f"20{year}"
        if 1 <= month <= 12 and _real(int(year) if year else 2028, month, day):
            return _on_or_after(today, month, day, int(year) if year else None)
    raise ValueError(
        f"Unrecognised date {value!r}: use tomorrow, a weekday, next <weekday>, in 2 weeks, "
        "the 14th, 14 Jan or YYYY-MM-DD."
    )

"""Did the person give a number? Guards that stop a tool saving amounts the model made up."""

from __future__ import annotations

import re

from agent.contract import ToolContext
from agent.prompts import ESTIMATE

# Numbers that say when, not how much: 07:30, 7pm, 7.30 am, 2026-12-05, the 5th.
# Left alone on purpose: "at 7" (could be "bench at 70") and 3/4 (could be a portion).
_WHEN = re.compile(
    r"\d{4}-\d{1,2}-\d{1,2}|\b\d{1,2}:\d{2}\b|\b\d{1,2}(?:[:.]\d{2})?\s*[ap]\.?m\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)\b",
    re.IGNORECASE,
)


def has_amount(text: str) -> bool:
    """Whether text holds a number that could be an amount (not a time or a date)."""
    return bool(re.search(r"\d", _WHEN.sub(" ", text)))


def gave_numbers(ctx: ToolContext) -> bool:
    """Whether the person gave any amount, in the entry or in an answer to a
    question, or asked for an estimate. Without that, a number is only a guess."""
    if ctx.entry is None:
        return True  # not from a typed entry (tests, imports): nothing to check
    if has_amount(ctx.entry.text):
        return True
    if ctx.job is None:
        return False
    answers = ctx.job.clarifications.filter(status="answered").values_list("answer", flat=True)
    return any(has_amount(a) or a.strip().casefold() == ESTIMATE.casefold() for a in answers)

"""Did the person give a number? Guards that stop a tool saving amounts the model made up."""

from __future__ import annotations

import re

from agent import spoken
from agent.contract import ToolContext
from agent.prompts import ESTIMATE, FALLBACKS

# Numbers that say when, not how much: 07:30, 7pm, 7.30 am, 2026-12-05, the 5th.
# Left alone on purpose: "at 7" (could be "bench at 70") and 3/4 (could be a portion).
_WHEN = re.compile(
    r"\d{4}-\d{1,2}-\d{1,2}|\b\d{1,2}:\d{2}\b|\b\d{1,2}(?:[:.]\d{2})?\s*[ap]\.?m\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)\b",
    re.IGNORECASE,
)


def has_amount(text: str) -> bool:
    """Whether text holds a number that could be an amount (not a time or a date), in
    digits or in words."""
    return bool(re.search(r"\d", _WHEN.sub(" ", spoken.digits(text))))


def _answers(ctx: ToolContext) -> list[str]:
    """Answers to this task's own questions."""
    if ctx.job is None:
        return []
    return list(ctx.job.clarifications.filter(status="answered").values_list("answer", flat=True))


def _entry_text(ctx: ToolContext) -> str:
    """The entry, plus what the person said when brigit asked what they meant (that
    answer is part of what the task reads, so "200 g rice" there is an amount given)."""
    from journal.models import Clarification, Entry, Job

    meant = Clarification.objects.filter(
        job__entry=ctx.entry, job__kind=Job.Kind.ANALYSE, status="answered"
    ).values_list("answer", flat=True)
    # A watch entry is Dagda's own question ("from 14:00 to 15:20 (80 min)"), not
    # something the person typed: only their answers count (review 4).
    typed = (
        "" if ctx.entry.source in (Entry.Source.WATCH, Entry.Source.CALENDAR) else ctx.entry.text
    )
    # What brigit learned from earlier answers ("my usual bowl" = 350 g) was the
    # person's own word too, so it counts as an amount they gave.
    learned = []
    if ctx.entry.pk:
        notes = ctx.entry.notes_used.all()
        if ctx.job is not None:
            notes = notes.filter(tracker__in=("", ctx.slug))
        learned = list(notes.values_list("meaning", flat=True))
    return " ".join([typed, *meant, *learned])


def asked_enough(ctx: ToolContext) -> bool:
    """Whether the person has answered two of this task's questions: a third gets nowhere
    (Ben, 23 Dec), so brigit makes the most of what they said."""
    return ctx.entry is not None and len(_answers(ctx)) >= 2


# "Same lunch as yesterday": the amounts are in the records, which brigit can look up.
_POINTS_BACK = re.compile(
    r"\b(?:same|again|usual|another|as (?:before|last time|yesterday)"
    r"|like (?:before|last|yesterday))\b",
    re.IGNORECASE,
)


def _said_before(ctx: ToolContext) -> bool:
    """Whether the message points back to food or drink already logged, in words or by
    being like an earlier message, so its amounts are the person's own (one brigit per
    message only: it can see them). Never for Gym:
    last week's weights are not today's."""
    from agent import whole
    from agent.registry import registry

    if ctx.job is None or not ctx.job.is_whole:
        return False
    tracker = registry.get(ctx.slug)
    if tracker is None or not tracker.note_amounts:
        return False
    text = _entry_text(ctx)
    return bool(_POINTS_BACK.search(text) or whole.like_earlier(ctx.entry, text))


def told_before(ctx: ToolContext, start: str) -> bool:
    """Whether this task was already sent back with a message that starts like this, so a
    doubt is raised once and brigit then decides."""
    return ctx.job is not None and ctx.job.tool_calls.filter(message__startswith=start).exists()


def _is(answer: str, choice: str) -> bool:
    return answer.strip().casefold() == choice.casefold()


def gave_numbers(ctx: ToolContext, *, besides_length: bool = False) -> bool:
    """Whether the person gave any amount, in the entry (with what they said they
    meant, if brigit asked) or in an answer to this task's questions, or picked a
    question's last button (estimate, or leave it blank). Without that, a number is
    only a guess. `besides_length`: a length of time alone ("an hour at the gym") isn't
    enough, for numbers it says nothing about (reps and weights)."""
    if ctx.entry is None:
        return True  # not from a typed entry (tests, imports): nothing to check

    def amount(text: str) -> bool:
        text = spoken.digits(text)
        if besides_length:
            return has_amount(spoken.without_lengths(text))
        return has_amount(text) or spoken.names_measure(text)

    if amount(_entry_text(ctx)) or (not besides_length and _said_before(ctx)):
        return True
    return any(amount(a) or any(_is(a, choice) for choice in FALLBACKS) for a in _answers(ctx))


def chose_estimate(ctx: ToolContext) -> bool:
    """Whether the person answered this task's question with "Use your best estimate"
    and gave no amount of their own, so any length brigit saves is its estimate."""
    if ctx.entry is None or ctx.job is None:
        return False
    answers = _answers(ctx)
    if not any(_is(a, ESTIMATE) for a in answers):
        return False
    return not has_amount(_entry_text(ctx)) and not any(has_amount(a) for a in answers)


_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
_HALF = re.compile(r"\b(\d+)\s*(?:and a half\b|½)", re.IGNORECASE)


def typed_numbers(ctx: ToolContext) -> list[float] | None:
    """Every number the person typed: in the entry, what they said they meant, and
    answers to this task's questions (thousands commas dropped: "8,500" is 8500).
    None when the call is not from a typed entry (tests, imports): nothing to check."""
    if ctx.entry is None:
        return None
    text = " ".join([_entry_text(ctx), *_answers(ctx)])
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", spoken.digits(text))
    text = _HALF.sub(lambda m: f"{m.group(1)}.5", text)  # "7 and a half" is 7.5
    return [float(n.replace(",", ".")) for n in _NUMBER.findall(text)]


def typed_text(ctx: ToolContext) -> str | None:
    """What the person typed, with their answers to this task's questions, in lower case
    with number words as digits. None when the call is not from a typed entry."""
    if ctx.entry is None:
        return None
    text = spoken.digits(" ".join([_entry_text(ctx), *_answers(ctx)]))
    return re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)


def typed_volume(ctx: ToolContext, ml: float) -> bool:
    """Whether they gave this much drink in any unit: 568 ml for "a pint", or 1000 ml for
    "two 500ml bottles"."""
    text = typed_text(ctx)
    if text is None:
        return True
    counts = {1.0, *(n for n in typed_numbers(ctx) or [] if 1 < n <= 20)}
    return any(abs(ml - v * n) <= ml * 0.01 for v in spoken.volumes(text) for n in counts)


def was_typed(ctx: ToolContext, value: float) -> bool:
    """Whether this number is one the person typed (to 0.05), so a tool can refuse
    numbers the model made up. True when there is nothing to check against."""
    numbers = typed_numbers(ctx)
    if numbers is None:
        return True
    return any(abs(n - value) < 0.05 for n in numbers)

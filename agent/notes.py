"""Notes: what brigit learned from the person's answers (Ben, 7 Dec), so a clarification
is never asked twice. A note is what a word or phrase means to the person ("napped" = a
nap, log it as sleep; "my usual bowl" = about 350 g), never a one-off answer.

Matching is plain Python: a note reaches brigit only when its phrase is in the entry
(case, small typos, plurals and filler words forgiven), so prompts stay small.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from agent import spoken
from agent.amounts import has_amount

MAX_NOTES = 8  # matched notes sent with one entry, longest phrase first
MAX_PHRASE_WORDS = 6
MAX_PHRASE = 60
MAX_MEANING = 200
# Left out when a phrase has two or more other words: "finished water bottle" matches
# "finished my water bottle". A one-word phrase keeps them ("the bike" is not "a bike").
FILLER = {"a", "an", "the", "my", "of", "some"}

ALERT_KIND = "dagda.note_learned"

HEADER_ANALYSE = "Known meanings (the person's own earlier answers; follow them):"
HEADER_TASK = (
    "Known meanings (the person's own earlier answers; use them instead of asking "
    "about the same thing):"
)


def words(text: str) -> list[str]:
    return re.sub(r"[^\w]+", " ", text.casefold()).split()


def normalise(text: str) -> str:
    return " ".join(words(text))


def _same(a: str, b: str) -> bool:
    if a == b or a.removesuffix("s") == b.removesuffix("s"):
        return True
    # A typo in a longer word ("naped", "botle"); short words must match exactly.
    return min(len(a), len(b)) >= 5 and SequenceMatcher(None, a, b).ratio() >= 0.8


def _content(tokens: list[str]) -> list[str]:
    return [t for t in tokens if t not in FILLER]


def phrase_in(phrase: str, text: str) -> bool:
    """Whether the phrase's words are in the text, in order and next to each other."""
    p, t = words(phrase), words(text)
    if not p:
        return False
    if len(_content(p)) >= 2:
        p, t = _content(p), _content(t)
    n = len(p)
    return any(
        all(_same(a, b) for a, b in zip(p, t[i : i + n], strict=True))
        for i in range(len(t) - n + 1)
    )


def find(text: str, tracker: str | None = None) -> list:
    """Notes whose phrase is in the text. With a tracker, only that tracker's notes and
    notes for any tracker; without one (splitting an entry up), every note."""
    from journal.models import Note

    notes = Note.objects.all()
    if tracker is not None:
        notes = notes.filter(tracker__in=("", tracker))
    found = [n for n in notes if phrase_in(n.phrase, text)]
    found.sort(key=lambda n: (-len(n.phrase), n.pk))
    return found[:MAX_NOTES]


def block(notes, header: str) -> str:
    if not notes:
        return ""
    return "\n".join([header, *(n.line() for n in notes)])


def amounts_allowed(tracker: str) -> bool:
    """Ben (7 Dec): meals and water notes can hold amounts ("my usual bowl" = 350 g);
    Gym and the rest hold names only, since lifts and nights change."""
    from agent.registry import registry

    found = registry.get(tracker) if tracker else None
    return bool(found and found.note_amounts)


_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def numbers(text: str) -> list[float]:
    return [float(n.replace(",", ".")) for n in _NUMBER.findall(text)]


def problem(phrase: str, meaning: str, tracker: str, said: str, typed=None) -> str:
    """Why this can't be a note ("" if it can). `said` is the entry with the person's
    answers: the phrase must be from it. `typed` are the numbers the person typed."""
    phrase, meaning = " ".join(phrase.split()), " ".join(meaning.split())
    if not words(phrase) or not meaning:
        return "Give the phrase and what it means."
    if len(phrase) > MAX_PHRASE or len(words(phrase)) > MAX_PHRASE_WORDS:
        return (
            f"The phrase must be at most {MAX_PHRASE_WORDS} words: just the words that "
            "mean something."
        )
    if len(meaning) > MAX_MEANING:
        return "Say what it means in one short sentence."
    if has_amount(phrase):
        return "The phrase must be words that come up again, not a time or an amount."
    if not phrase_in(phrase, said):
        return "The phrase must be words from the person's message, as they typed them."
    if has_amount(meaning):
        if not amounts_allowed(tracker):
            return (
                "This tracker's notes hold names and meanings only, never amounts. "
                "Leave the number out, or don't remember this."
            )
        if typed is not None:
            for value in numbers(meaning):
                if spoken.standard_size(value, f"{phrase} {meaning}"):
                    return "That is a standard size: just use it, there is nothing to remember."
                if not any(abs(value - n) < 0.05 for n in typed):
                    return (
                        f"{value:g} is not a number the person gave. Only remember what they said."
                    )
    return ""


def save(
    *,
    phrase: str,
    meaning: str,
    tracker: str,
    entry=None,
    question: str = "",
    answer: str = "",
):
    """Save a note brigit learned (or update the one with the same phrase and tracker),
    and say so in the bell's Alerts tab with a Forget key."""
    from agent.contract import AlertEvent
    from alerts.service import notify
    from journal.models import Note

    phrase, meaning = " ".join(phrase.split()), " ".join(meaning.split())
    key = normalise(phrase)
    note = next(
        (n for n in Note.objects.filter(tracker=tracker) if normalise(n.phrase) == key), None
    )
    if note is None:
        note = Note(phrase=phrase, tracker=tracker)
    note.meaning = meaning
    note.source = Note.Source.BRIGIT
    note.learned_from = entry
    note.question = question
    note.answer = answer
    note.save()
    notify(
        ALERT_KIND,
        AlertEvent(
            text=f"brigit learned: “{note.phrase}” means {note.meaning}",
            url=note.get_absolute_url(),
            dedupe=f"note:{note.pk}:{int(note.updated_at.timestamp())}",
        ),
    )
    return note


def forget_alerts(note_id: int) -> None:
    from journal.models import Alert

    Alert.objects.filter(kind=ALERT_KIND, dedupe__startswith=f"note:{note_id}:").delete()

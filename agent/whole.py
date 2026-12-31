"""One brigit for a whole message (Ben, 23 Dec: "more like an agent layer").

The split design rewrites a message into tasks, and each worker sees only its rewritten
piece: "S&B pasta" became "spaghetti and bolognese", "snack 2100" became 2,100 kcal. Here
the first step only picks which trackers might be needed, and changes no words. Then one
task gets the message as typed, those trackers' tools and rules, and what the person
logged recently. It can open another tracker part way, and compares what it saved with
the message before it finishes.

Switched on by LLM_WHOLE_MESSAGE. The task is an ordinary Job (kind task) with no
`tracker`, so undo, stop, questions and the bell work as before. agent.runner runs it.
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import Literal

from django.utils import timezone
from pydantic import BaseModel, Field, ValidationError

from agent import prompts, rules, spoken
from agent.contract import ToolContext, ToolResult
from agent.registry import registry
from agent.schema import compact_schema
from dagda import days

OPEN = "open_tracker"
MAX_ROUNDS = 24  # a message can hold several meals; each lookup or question is a round

RECENT_HOURS = 36
MAX_RECENT = 6
SIMILAR_DAYS = 90
MAX_SIMILAR = 2
MAX_SAVED_CHARS = 400


# --- picking trackers ---------------------------------------------------------


class Route(BaseModel):
    trackers: list[str] = Field(description="Tracker names from the list")
    mode: Literal["change", "ask"] = "change"


def by_words(text: str) -> list[str]:
    """Trackers the words themselves call for, whatever brigit picks: "dinner at half 6"
    was once read as a calendar plan only, and the meal was lost."""
    return [
        t.slug
        for t in registry.enabled()
        if t.words and re.search(rf"\b(?:{t.words})\b", text, re.IGNORECASE)
    ]


def in_order(slugs) -> list[str]:
    """Enabled trackers only, always in the same order, so llama.cpp can reuse its cache
    of the prompt for the same set."""
    wanted = set(slugs)
    return [t.slug for t in registry.enabled() if t.slug in wanted]


def read_route(raw: str) -> Route:
    """brigit's reply as a Route. Raises ValueError when it isn't one."""
    start, end = raw.find("{"), raw.rfind("}")
    try:
        route = Route.model_validate_json(raw[start : end + 1] if 0 <= start < end else raw)
    except ValidationError as exc:
        raise ValueError(f"{exc.errors()[0]['msg']}") from exc
    known = {name: t.slug for t in registry.enabled() for name in (t.slug, t.name.casefold())}
    route.trackers = [
        known[s.strip().casefold()] for s in route.trackers if s.strip().casefold() in known
    ]
    return route


def tracker_lines(slugs=None) -> str:
    trackers = [t for t in registry.enabled() if slugs is None or t.slug in slugs]
    return "\n".join(
        f"- {t.slug}{f' ({t.name})' if t.name.casefold() != t.slug else ''}: {t.description}"
        for t in trackers
    )


def names(slugs) -> str:
    """The trackers' names for people: "Meals and Water"."""
    found = [t.name for s in slugs if (t := registry.get(s))]
    return " and ".join(filter(None, [", ".join(found[:-1]), *found[-1:]]))


# --- opening another tracker --------------------------------------------------


class OpenArgs(BaseModel):
    model_config = {"extra": "forbid"}

    tracker: str = Field(description="One tracker name from the ones listed as not open")


def open_spec() -> dict:
    return {
        "type": "function",
        "function": {
            "name": OPEN,
            "description": "Get another tracker's tools and rules, when part of the message "
            "needs one you were not given.",
            "parameters": compact_schema(OpenArgs),
        },
    }


def open_tracker(job, ctx: ToolContext, raw_args: str) -> tuple[ToolResult, dict]:
    """Add a tracker to the task. Its rules come back as the tool's result, and its tools
    are there from the next round."""
    arguments: dict = {}
    try:
        arguments = json.loads(raw_args or "{}")
        wanted = OpenArgs.model_validate(arguments).tracker.strip().casefold()
    except (json.JSONDecodeError, ValidationError) as exc:
        return ToolResult(False, f"Invalid arguments for {OPEN}: {exc}"), arguments
    tracker = next((t for t in registry.enabled() if wanted in (t.slug, t.name.casefold())), None)
    if tracker is None:
        known = ", ".join(t.slug for t in registry.enabled())
        return ToolResult(False, f"There is no tracker {wanted!r}. Trackers: {known}."), arguments
    if tracker.slug in job.trackers:
        return ToolResult(True, f"{tracker.name} is already open. Use its tools."), arguments
    job.trackers = in_order([*job.trackers, tracker.slug])
    job.save(update_fields=["trackers", "updated_at"])
    rules = tracker_rules(tracker, job)
    now = tracker.context(ctx)
    return (
        ToolResult(
            True,
            f"{tracker.name} is open: you have its tools now.",
            {"rules": rules, **({"now": now} if now else {})},
        ),
        arguments,
    )


LATE_NIGHT = (
    'So for something that already happened, "20th 0000" or "1am on the 20th" is '
    "the end of the evening of the 19th: give the 19th as the date. Sleep is the exception: "
    "it goes by the real date they woke"
)

# --- the prompt ---------------------------------------------------------------


def tracker_rules(tracker, job) -> str:
    """One tracker's part of the fixed prompt: what it is for, its date words and last
    button, and its notes for this kind of message."""
    lines = [f"## {tracker.name} ({tracker.slug})", tracker.guidance.strip()]
    if tracker.date_words != prompts.DATE_WORDS:
        lines.append(f"- Dates for this tracker: {tracker.date_words}.")
    if job.mode == "change":
        choice, rule = tracker.fallback_for(job)
        lines.append(f'- Its questions end with a button "{choice}". {rule}')
    lines.append(tracker.notes_for(job.mode))
    return "\n".join(line for line in lines if line)


def system(job, *, talk: bool = False) -> str:
    """The fixed part. `talk`: for one running conversation (agent.conversation)."""
    slugs = job.trackers
    closed = [t.slug for t in registry.enabled() if t.slug not in slugs]
    open_rules = "\n\n".join(tracker_rules(registry.get(s), job) for s in slugs if registry.get(s))
    if not slugs:
        others = f"No tracker is open yet. Open the ones you need first:\n{tracker_lines()}"
    elif closed:
        others = f"Not open (call {OPEN} if part of the message needs one): {', '.join(closed)}."
    else:
        others = ""
    if talk:
        hour = days.start_hour()
        late = f"\n- Their days run {hour:02d}:00 to {hour:02d}:00. {LATE_NIGHT}." if hour else ""
        others = f"{others}\n\n{prompts.TALK_RULES}{late}".strip()
    return prompts.whole_system(mode=job.mode, rules=open_rules, others=others)


def user(job, ctx: ToolContext, *, text: str, now_text: str, notes: str) -> str:
    if days.start_hour():
        now_text += f". {LATE_NIGHT}"
    contexts = []
    for slug in job.trackers:
        tracker = registry.get(slug)
        facts = tracker.context(ctx) if tracker else ""
        if facts:
            contexts.append(f"{tracker.name} now:\n{facts}")
    parts = [f"Current date and time: {now_text}", *contexts]
    if agreed := rules.opening():
        parts.append(agreed)
    if job.entry.pk:
        parts += [block for block in (recent(job.entry), similar(job.entry, text)) if block]
    if notes:
        parts.append(notes)
    parts.append(f"Message, exactly as typed:\n{text}")
    return "\n\n".join(parts)


# --- what they logged before --------------------------------------------------


def saved_lines(entry) -> list[str]:
    from journal import queue

    return [
        f"{tracker.name}: {' '.join(r.label.split())}"
        for tracker, records in queue.entry_records(entry)
        for r in records
    ]


def _line(entry, *, numbered: bool = False) -> str:
    when = timezone.localtime(entry.created_at)
    saved = "; ".join(saved_lines(entry))
    if len(saved) > MAX_SAVED_CHARS:
        saved = f"{saved[:MAX_SAVED_CHARS]}..."
    if not saved:
        waiting = entry.is_active or entry.status == "needs_input"
        saved = "nothing yet (not finished)" if waiting else "nothing"
    text = " ".join(entry.text.split())[:200]
    number = f"#{entry.pk}, " if numbered else ""
    return f"- {number}{when:%a %d %b %H:%M}: “{text}” saved {saved}{_said(entry)}"


def _said(entry) -> str:
    """brigit's side of an earlier message: a question still open, or its reply when there
    was nothing to save, so an answered question doesn't look like one that went wrong."""
    from journal.models import Clarification, Job

    asked = Clarification.objects.filter(job__entry=entry, status=Clarification.Status.OPEN)
    if open_now := [" ".join(q.question.split()) for q in asked]:
        return f". You asked, not answered yet: “{' / '.join(open_now)[:MAX_SAVED_CHARS]}”"
    if entry.status != "done" or saved_lines(entry):
        return ""
    replies = entry.jobs.filter(kind=Job.Kind.TASK).values_list("result", flat=True)
    reply = " ".join(" ".join(replies).split())
    return f". You said: “{reply[:MAX_SAVED_CHARS]}”" if reply else ""


def _earlier(entry, since):
    from journal.models import Entry

    return (
        Entry.objects.filter(
            created_at__gte=since,
            created_at__lt=entry.created_at,
            source__in=(Entry.Source.WEB, Entry.Source.API),
            undone_at__isnull=True,
            cancelled_at__isnull=True,
        )
        .exclude(pk=entry.pk)
        .order_by("-created_at", "-id")
    )


def recent(entry) -> str:
    """The last few things they typed and what was saved, newest last: "the snack 15 mins
    ago", or the same thing typed again because it went wrong."""
    since = entry.created_at - timedelta(hours=RECENT_HOURS)
    found = list(_earlier(entry, since)[:MAX_RECENT])
    if not found:
        return ""
    return "\n".join(["Their last messages:", *(_line(e) for e in reversed(found))])


# Words that say when or how, not what: they don't make two messages alike.
_COMMON = {
    *("a an the my of on in at to for with and some had have was is it i this that").split(),
    *("log add new another today yesterday tonight morning breakfast lunch dinner").split(),
    *("snack supper am pm x g kg ml l").split(),
}


def _content(text: str) -> set[str]:
    words = re.findall(r"[^\W\d_]+(?:&[^\W\d_]+)*", spoken.digits(text).casefold())
    return {w for w in words if w not in _COMMON}


def _alike(wanted: set[str], words: set[str]) -> bool:
    """Whether most of both messages is the same."""
    return bool(wanted and words) and len(wanted & words) / len(wanted | words) >= 0.6


def like_earlier(entry, text: str) -> bool:
    """Whether they logged the same thing before, however recently, so its amounts are in
    what brigit was shown: yesterday's roll came with its ketchup (entry 81)."""
    wanted = _content(text)
    since = entry.created_at - timedelta(days=SIMILAR_DAYS)
    return any(_alike(wanted, _content(e.text)) and saved_lines(e) for e in _earlier(entry, since))


def last_ones(now) -> tuple[str, list[int]]:
    """The last few messages before a moment, for the start of a conversation, and which
    they were. One brigit is still working on comes in its own turn."""
    from journal.models import Entry

    since = now - timedelta(hours=RECENT_HOURS)
    found = _earlier(Entry(created_at=now), since)[: MAX_RECENT * 2]
    found = [e for e in found if not e.is_active][:MAX_RECENT]
    lines = [_line(e, numbered=True) for e in reversed(found)]
    return "\n".join(["Their last messages:", *lines]) if found else "", [e.pk for e in found]


def similar(entry, text: str, skip=()) -> str:
    """Older messages about the same thing, so "bacon and lorne on a roll" is logged as it
    was last time instead of being asked about again. `skip`: ones brigit has already."""
    wanted = _content(text)
    if not wanted:
        return ""
    recent_from = entry.created_at - timedelta(hours=RECENT_HOURS)
    shown = set(skip) or set(_earlier(entry, recent_from).values_list("pk", flat=True)[:MAX_RECENT])
    found, seen = [], set()
    for old in _earlier(entry, entry.created_at - timedelta(days=SIMILAR_DAYS)):
        words = _content(old.text)
        key = frozenset(words)
        if old.pk in shown or key in seen or not _alike(wanted, words):
            continue
        seen.add(key)
        if saved_lines(old):
            found.append(old)
        if len(found) == MAX_SIMILAR:
            break
    if not found:
        return ""
    return "\n".join(["Earlier messages like this one:", *(_line(e) for e in found)])


# --- the check before finishing -----------------------------------------------


def worth_checking(text: str) -> bool:
    """Whether the message holds enough to get wrong: a number, or more than one thing.
    "Glass of water" doesn't, and a check costs another call."""
    return bool(re.search(r"\d|[,;+\n]|\band\b", spoken.digits(text), re.IGNORECASE))


_WEIGHT = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(kg|g|grams?|ml|l|litres?)\b", re.IGNORECASE)


def _weights(text: str) -> list[tuple[str, float]]:
    """Every weight and volume in a text: as written, and in g or ml."""
    return [
        (m[0], float(m[1]) * (1000 if m[2].lower() in ("kg", "l", "litre", "litres") else 1))
        for m in _WEIGHT.finditer(text)
    ]


def _unmatched(text: str, lines: list[str]) -> list[str]:
    """Weights they typed that no record has: one was once saved 50 g short and
    checked as fine (entry 117). Several of something count: 2 x 500 ml is 1000 g."""
    saved = [value for _, value in _weights(" ".join(lines))]
    return [
        said
        for said, value in _weights(spoken.digits(text))
        if value and not any(abs(s - value * n) <= 0.5 for s in saved for n in range(1, 13))
    ]


def check(job, text: str) -> str:
    lines = saved_lines(job.entry)
    look = [t.overlooked(text, job.entry) for t in registry.enabled()]
    if lines and (off := _unmatched(text, lines)):
        look.insert(
            0,
            f"They typed {' and '.join(off)}, which no record shows. "
            "A weight only becomes another one if they called it raw or dry: if they didn't, "
            "put theirs back.",
        )
    saved = "\n".join(f"- {line}" for line in lines) or "- nothing"
    if look := " ".join(filter(None, look)):
        saved = f"{saved}\n\n{look}"
    return prompts.CHECK_SAVED.format(message=text, saved=saved)

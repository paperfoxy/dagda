"""One running conversation with brigit (Ben, 24 Dec: "hold onto a single context window
and only move to a new one when it needs condensed").

With agent.whole each message starts from nothing but a few recent lines. Here every message
joins the same conversation, so "the same again" and "no, the other one" have something to
point at, and brigit (llama.cpp) only reads what is new. That only works while nothing
already said changes: messages are added at the end and never edited, and every tracker's
tools and rules are there from the start.

What happens outside the conversation is told to it before the next message: an answer to a
question, a record edited or undone by hand, new numbers from a tracker.

Each morning, when the Dagda day changes, it works out whether an average day's messages
would still fit (Ben, 26 Dec: "AVG log * AVG logs"). If not, brigit condenses it before the
day starts: it brings its notes about the person up to date (Memory), and a new conversation
starts from those and the last few messages. If a busy day fills it anyway, it condenses then.

Switched on by LLM_CONVERSATION. Everything about one message (its Job, undo, stop,
questions) works as in agent.whole.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from agent import prompts, whole
from agent.contract import ToolContext
from agent.llm import Cancelled, LLMClient, LLMError, LLMUnavailable, ShuttingDown
from agent.registry import registry
from dagda import days
from journal.models import Clarification, Conversation, Entry, Job, Memory, Upkeep

logger = logging.getLogger(__name__)

QUIET = timedelta(minutes=10)  # nothing said for this long counts as idle
CHARS_PER_TOKEN = 3.3  # measured on brigit's rules and tools, for when it gives no count
OPENING = 3  # messages in a new conversation: the rules, what brigit knows, its "Ready."
RECENT = timedelta(days=28)  # how far back an average day is worked out from
USUAL_LOG = 1300  # tokens one message adds, measured over 23 real ones, until there are 5
MAX_MEMORY = 6000  # characters; brigit is asked for much less
WORTH_SHOWING = timedelta(minutes=1)  # a read shorter than this isn't kept for History
RETRY_KEY = "conversation:retry-later"
RETRY_S = 600


def on() -> bool:
    return settings.LLM_CONVERSATION


def current() -> Conversation | None:
    return Conversation.objects.filter(ended_at=None).order_by("-pk").first()


def memory() -> Memory | None:
    """What brigit knows, as it stands (every earlier version is kept)."""
    return Memory.objects.order_by("-pk").first()


# --- starting one -------------------------------------------------------------


def _stand_in() -> Job:
    """The rules don't depend on a message: this fills in where one is expected."""
    return Job(
        entry=Entry(text=""),
        kind=Job.Kind.TASK,
        mode=Job.Mode.CHANGE,
        trackers=[t.slug for t in registry.enabled()],
    )


def _fixed(job: Job) -> tuple[str, list[dict]]:
    """The rules and tools, which stay the same for a whole conversation."""
    from agent.runner import _task_tools

    return whole.system(job, talk=True), _task_tools(job)


def _facts(ctx: ToolContext, slugs) -> dict[str, str]:
    trackers = [t for s in slugs if (t := registry.get(s))]
    return {t.slug: text for t in trackers if (text := t.context(ctx))}


def start(now=None) -> Conversation:
    """A new conversation, opened with what brigit knows and the last few messages."""
    now = now or timezone.now()
    job = _stand_in()
    system, tools = _fixed(job)
    facts = _facts(ToolContext(now=timezone.localtime(now)), job.trackers)
    known = memory()
    parts = [
        prompts.TALK_KNOWN.format(memory=known.text)
        if known and known.text.strip()
        else prompts.TALK_KNOWS_NOTHING
    ]
    last, shown = whole.last_ones(now)
    if last:
        parts.append(last)
    parts += [f"{registry.get(slug).name} now:\n{text}" for slug, text in facts.items()]
    parts.append(prompts.TALK_READY)
    with transaction.atomic():
        Conversation.objects.filter(ended_at=None).update(ended_at=now)
        return Conversation.objects.create(
            started_at=now,
            last_at=now,
            trackers=job.trackers,
            tools=tools,
            facts=facts,
            told={str(pk): _saved(pk) for pk in shown},
            memory=known,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": "\n\n".join(parts)},
                {"role": "assistant", "content": "Ready."},
            ],
        )


def _changed_rules(conv: Conversation) -> bool:
    """Whether Dagda was updated, or a tracker switched on or off, since it started."""
    system, tools = _fixed(_stand_in())
    # compared as stored: JSON has no tuples
    return conv.messages[0]["content"] != system or conv.tools != json.loads(json.dumps(tools))


def size(conv: Conversation) -> int:
    """Tokens in it so far: brigit's own count, else worked out from its length."""
    text = json.dumps([conv.messages, conv.tools], ensure_ascii=False)
    return conv.tokens or round(len(text) / CHARS_PER_TOKEN)


def _room() -> int:
    """How big it may be when a message arrives: one message with several foods and a few
    questions can add 6,000 tokens or more."""
    limit = settings.LLM_CONTEXT_TOKENS
    return limit - min(8000, limit // 5)


def ready(client: LLMClient, now=None) -> Conversation:
    """The conversation for the next message, moving to a new one first if it has to."""
    conv = current()
    if conv is None:
        return start(now)
    if _changed_rules(conv) or size(conv) > _room():
        if not conv.turns:
            return start(now)
        return move_on(conv, client, now)
    return conv


# --- one message --------------------------------------------------------------


def _line_changes(before: str, now: str) -> list[str]:
    """What is different in a tracker's facts. A long list ("Most used foods: a; b; c") only
    gives its new items, as it is mostly reordered."""
    old_lines, new_lines = before.splitlines(), now.splitlines()
    lists = {
        line.split(": ", 1)[0]: line for line in old_lines if ": " in line and line.count("; ") > 2
    }
    out, kept = [], set()
    for line in new_lines:
        if line in old_lines:
            continue
        label = line.split(": ", 1)[0]
        if label in lists and ": " in line:
            kept.add(lists[label])
            had = set(lists[label].split(": ", 1)[1].split("; "))
            fresh = [i for i in line.split(": ", 1)[1].split("; ") if i not in had]
            if fresh:
                out.append(f"{label}, new or changed: {'; '.join(fresh)}")
        else:
            out.append(line)
    # an event taken out of the calendar; not "Today so far: ...", which has a new line
    labels = {line.split(": ", 1)[0] for line in new_lines}
    for line in old_lines:
        if line in new_lines or line in kept or line.split(": ", 1)[0] in labels:
            continue
        out.append(f"No longer there: {line}")
    return out


def _fact_changes(conv: Conversation, ctx: ToolContext) -> list[str]:
    facts = _facts(ctx, conv.trackers)
    out = []
    for slug, text in facts.items():
        if lines := _line_changes(conv.facts.get(slug, ""), text):
            out.append(f"{registry.get(slug).name} now:\n" + "\n".join(lines))
    conv.facts = facts
    return out


def _saved(pk: int) -> list[str]:
    entry = Entry.objects.filter(pk=pk).first()
    return whole.saved_lines(entry) if entry else []


def _record_changes(conv: Conversation, but: int | None = None) -> list[str]:
    """Records of earlier messages that were edited, undone or deleted by hand since."""
    out = []
    for key, before in conv.told.items():
        now = _saved(int(key))
        if now != before:
            conv.told[key] = now
            if int(key) != but:
                out.append(f"- #{key} now has {'; '.join(now)}" if now else f"- #{key} has nothing")
    return ["They changed these by hand since:", *out] if out else []


def _memory_change(conv: Conversation) -> str:
    known = memory()
    if known is None or known.pk == conv.memory_id:
        return ""
    conv.memory = known
    return prompts.TALK_MEMORY_EDITED.format(memory=known.text.strip() or "(nothing)")


def _skipped(conv: Conversation) -> str:
    """Questions they closed without an answer since the last message."""
    closed = Clarification.objects.filter(
        job__conversation=conv,
        status=Clarification.Status.DISMISSED,
        answered_at__gt=conv.last_at,
    )
    lines = [f"- #{q.job.entry_id}: {q.question}" for q in closed.select_related("job")]
    return "\n".join(["They skipped these questions of yours:", *lines]) if lines else ""


def _news(conv: Conversation, ctx: ToolContext, but: int | None = None) -> list[str]:
    changes = "\n".join(_record_changes(conv, but))
    news = (_memory_change(conv), changes, _skipped(conv), *_fact_changes(conv, ctx))
    return [part for part in news if part]


def turn(conv: Conversation, job: Job, ctx: ToolContext, *, text, now_text, notes) -> dict:
    """One message as brigit gets it: what changed since the last, then their words."""
    pk = job.entry_id
    again = " (the same message read again: what it saved before was taken out)"
    shown = {int(key) for key in conv.told}
    parts = [
        f"Message #{pk}{again if pk in shown else ''}, typed {now_text}",
        *_news(conv, ctx, but=pk),
        whole.similar(job.entry, text, skip=shown),
        notes,
        f"Exactly as typed:\n{text}",
    ]
    return {"role": "user", "content": "\n\n".join(p for p in parts if p)}


def answer_turn(job: Job, answers: str) -> dict:
    """The person's answers as a message of their own: others may have come in between, or
    a new day may have started."""
    when = timezone.localtime(job.entry.created_at)
    about = (
        f"Message #{job.entry_id} (“{job.entry.text.strip()[:300]}”, typed {when:%a %d %b %H:%M})"
    )
    saved = "; ".join(whole.saved_lines(job.entry)) or "nothing"
    parts = [f"{about}. {answers}", f"Saved for it so far: {saved}.", "Carry on with that message."]
    return {"role": "user", "content": "\n\n".join(parts)}


class InConversation:
    """The client a message's task talks through: it sends the conversation so far and then
    the task's own messages, which join the conversation when the task pauses or ends."""

    def __init__(self, client: LLMClient, conv: Conversation, job: Job, now=None) -> None:
        self.client, self.conv, self.job, self.now = client, conv, job, now
        self.moved = False

    def chat(self, messages, tools, *, thinking):
        try:
            return self._send(messages, thinking)
        except (LLMUnavailable, Cancelled, ShuttingDown):
            raise
        except LLMError as exc:
            if self.moved or "context" not in str(exc).lower():
                raise
        # Full part way through a message: condense what came before it, and carry on.
        self.moved = True
        self.conv = move_on(self.conv, self.client, self.now)
        self.job.conversation = self.conv
        self.job.save(update_fields=["conversation", "updated_at"])
        return self._send(messages, thinking)

    def _send(self, messages, thinking):
        earlier = self.conv.messages
        reply = _chat(self.client, [*earlier, *messages], self.conv, len(earlier), thinking)
        self.conv.tokens = _tokens(self.client)
        return reply

    def join(self) -> None:
        """Add the task's messages to the conversation."""
        messages = list(self.job.messages)
        if not any(m.get("role") == "assistant" for m in messages):
            return  # brigit never got to answer it
        last = messages[-1]
        if last.get("tool_calls"):
            # Its question is out. The answer comes later as a message (answer_turn).
            sent = json.dumps({"ok": True, "message": prompts.TALK_ASKED})
            messages.append({"role": "tool", "tool_call_id": last["tool_calls"][-1]["id"]})
            messages[-1]["content"] = sent
        with transaction.atomic():
            conv = Conversation.objects.select_for_update().get(pk=self.conv.pk)
            conv.messages = [*conv.messages, *messages]
            conv.told = {**self.conv.told, str(self.job.entry_id): []}
            conv.told = {key: _saved(int(key)) for key in conv.told}
            conv.facts, conv.memory = self.conv.facts, self.conv.memory
            conv.tokens = self.conv.tokens
            conv.turns += 1
            conv.last_at = self.now or timezone.now()
            conv.save()


class _Brigit:
    """Whether brigit holds the conversation in its memory, as far as this worker knows. It
    forgets when llama-server restarts, and reading it all again takes half an hour or more."""

    has_read = False


_brigit = _Brigit()


def _is_up(client) -> bool:
    while hasattr(client, "client"):
        client = client.client
    return client.up() if hasattr(client, "up") else True


def _chat(client, messages, conv, earlier: int, thinking: bool):
    """Send it, telling the call log how much of it was there before (it isn't saved again
    with every call)."""
    inner = client
    while inner is not None:
        if hasattr(inner, "earlier"):
            inner.earlier = earlier
        inner = getattr(inner, "client", None)
    try:
        reply = client.chat(messages, conv.tools, thinking=thinking)
    except LLMUnavailable:
        _brigit.has_read = False
        raise
    _brigit.has_read = True
    return reply


def _tokens(client) -> int:
    """How big the conversation is after the last call, by brigit's count (0 if unknown)."""
    while hasattr(client, "client"):
        client = client.client
    usage = (getattr(client, "last_response", None) or {}).get("usage") or {}
    return (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0)


# --- condensing ---------------------------------------------------------------


def _their_answers(conv: Conversation) -> str:
    """What they told brigit when it asked, in their words: where most corrections are
    ("2000 was referring to the time", which the first real notes left out)."""
    given = Clarification.objects.filter(
        job__conversation=conv,
        status=Clarification.Status.ANSWERED,
        answered_at__gte=conv.started_at,
    ).order_by("id")
    usual = {f.casefold() for f in prompts.FALLBACKS}
    lines = [
        f"- #{q.job.entry_id}, you asked “{q.question}”: “{q.answer}”"
        for q in given.select_related("job")
        if q.answer.casefold() not in usual
    ]
    return "\n".join(["What they told you when you asked:", *lines]) if lines else ""


_EDIT = re.compile(r"(add|change|drop)\b\s*#?(\d+)?\s*[:.)-]*\s*(.*)", re.IGNORECASE)


def _is_note(line: str) -> bool:
    """A line of the notes, not a heading the person typed ("About food:")."""
    return bool(line.strip()) and not line.rstrip().endswith(":")


def _bare(line: str) -> str:
    return line.strip().removeprefix("- ").removeprefix("* ").strip()


def _rewritten(reply: str) -> str | None:
    """All of its notes written again in its own way ("NOTES: ..."), as it laid them out."""
    match = re.match(r"\W*notes\W*?:\W*?(?:\n|\s)(.*)", reply.strip(), re.IGNORECASE | re.DOTALL)
    return match[1].strip() if match else None


def _left_out(before: str, after: str) -> list[str]:
    """The old notes that new ones written from scratch don't seem to hold: most of a
    note's words, or a number in it, are gone. The first notes brigit wrote again lost every
    old one without a word (the replay of 26 Dec)."""
    there = whole.content(after)
    numbers = set(re.findall(r"\d+", after))
    out = []
    for line in filter(_is_note, before.splitlines()):
        note = re.sub(r"\(#[^)]*\)", "", _bare(line))
        words = whole.content(note)
        gone = set(re.findall(r"\d+", note)) - numbers
        if gone or (words and len(words & there) < len(words) / 2):
            out.append(_bare(line))
    return out


def edited(text: str, reply: str) -> str | None:
    """The notes with brigit's changes made, or None if the reply holds none. A note it
    doesn't mention stays; when it writes them all again, `_left_out` finds what went."""
    if (whole_text := _rewritten(reply)) is not None:
        return whole_text if 0 < len(whole_text) <= MAX_MEMORY else None
    lines = [line for line in text.splitlines() if line.strip()]
    numbered = [n for n, line in enumerate(lines) if _is_note(line)]
    have = {_bare(line).casefold() for line in lines}
    added, understood = [], False
    for raw in reply.splitlines():
        raw = raw.strip()
        match = _EDIT.match(_bare(raw))
        if match:
            what, number, words = match[1].lower(), match[2], _bare(match[3])
        elif raw.startswith(("- ", "* ")):  # a note with no word in front is a new one
            what, number, words = "add", None, _bare(raw)
        else:
            understood = understood or raw.strip(".").upper() == "SAME"
            continue
        if what == "add":
            understood = True
            if words and words.casefold() not in have:
                have.add(words.casefold())
                added.append(f"- {words}")
            continue
        at = int(number) - 1 if number else -1
        if not 0 <= at < len(numbered) or (what == "change" and not words):
            continue
        understood = True
        lines[numbered[at]] = f"- {words}" if what == "change" else ""
    if not understood:
        return None
    lines = [*filter(None, lines), *added]
    while len("\n".join(lines)) > MAX_MEMORY:  # the oldest go first
        lines.pop(0)
    return "\n".join(lines)


@contextmanager
def _shown(kind: str, conv: Conversation) -> Iterator[Upkeep]:
    """Keep track of what brigit is doing on its own while inside, so it can be seen."""
    rows = Upkeep.objects.filter(conversation=conv, kind=kind)
    rows.filter(state=Upkeep.State.FAILED).delete()  # this is another go at it
    work = Upkeep.objects.create(kind=kind, conversation=conv, started_at=timezone.now())
    state, note = Upkeep.State.DONE, ""
    try:
        yield work
    except Cancelled:
        state, note = Upkeep.State.STOPPED, "Stopped because you cancelled the entry it was for."
        raise
    except ShuttingDown:
        state, note = Upkeep.State.STOPPED, "Stopped because Dagda restarted."
        raise
    except LLMUnavailable:
        state, note = Upkeep.State.STOPPED, "Stopped because brigit went away."
        raise
    except BaseException:
        state, note = Upkeep.State.FAILED, "It will try again."
        if kind == Upkeep.Kind.CONDENSE:
            note = "It couldn't update its notes, so they stay as they were."
        raise
    finally:
        now = timezone.now()
        quick = now - work.started_at < WORTH_SHOWING
        if quick and (state == Upkeep.State.STOPPED or (kind, state) == ("prime", "done")):
            work.delete()  # brigit still remembered it, or had barely begun
        else:
            work.state, work.finished_at, work.note = state, now, work.note or note
            work.save()


def condense(conv: Conversation, client: LLMClient) -> None:
    with _shown(Upkeep.Kind.CONDENSE, conv) as work:
        work.note = _write_notes(conv, client)


def _notes_changed(before: str, after: str) -> str:
    old, new = ({_bare(line) for line in t.splitlines() if _is_note(line)} for t in (before, after))
    written, out = len(new - old), len(old - new)
    if not written and not out:
        return "Nothing new to note."
    parts = [f"{written} note{'s' if written != 1 else ''} written" if written else ""]
    parts.append(f"{out} taken out" if out else "")
    return ", ".join(filter(None, parts)) + "."


def _numbered(text: str) -> str:
    """The notes as they are laid out, with a number on each line `edited` can change."""
    lines, n = [], 0
    for line in filter(str.strip, text.splitlines()):
        if _is_note(line):
            n += 1
            line = f"{n}. {_bare(line)}"
        lines.append(line)
    return "\n".join(lines)


def _kept(before: str, text: str, messages: list[dict], conv, client) -> str:
    """Notes written from scratch, plus any old ones brigit left out without meaning to: it
    is shown those and decides."""
    gone = _left_out(before, text)
    if not gone:
        return text
    listed = "\n".join(f"{n}. {note}" for n, note in enumerate(gone, 1))
    ask = {"role": "user", "content": prompts.LEFT_OUT.format(notes=listed)}
    reply = _chat(client, [*messages, ask], conv, len(conv.messages), False).content.strip()
    if re.match(r"\W*ok\b", reply, re.IGNORECASE):
        return text
    named = {int(n) for n in re.findall(r"\d+", reply)}
    # no clear answer keeps them all: a note too many does less harm than one lost
    keep = [note for n, note in enumerate(gone, 1) if n in named] or gone
    return "\n".join([text, *(f"- {note}" for note in keep)])


def _write_notes(conv: Conversation, client: LLMClient) -> str:
    """Bring brigit's notes up to date from this conversation, as a new version if anything
    changed, and say what did. How they are written is up to brigit (Ben, 26 Dec: "in a way
    that lets it understand best"). It has just read all of it, so asking at the end costs
    little more than the writing."""
    known = memory()
    before = known.text if known else ""
    limit = f"{MAX_MEMORY - 1000:,}"  # leaves room for a few it wants to keep after all
    now = prompts.NOTES_NOW.format(notes=_numbered(before)) if before.strip() else prompts.NO_NOTES
    parts = [prompts.CONDENSE.format(notes=now, limit=limit), _their_answers(conv)]
    ask = {"role": "user", "content": "\n\n".join(p for p in parts if p)}
    messages = [*conv.messages, ask]
    for _attempt in range(2):
        reply = _chat(client, messages, conv, len(conv.messages), False)
        text = None if reply.tool_calls else edited(before, reply.content)
        if text is not None:
            if _rewritten(reply.content) is not None:
                said = {"role": "assistant", "content": reply.content}
                text = _kept(before, text, [*messages, said], conv, client)
            if text != before.strip():
                Memory.objects.create(text=text, source=Memory.Source.BRIGIT)
            return _notes_changed(before, text)
        again = f"{ask['content']}\n\n{prompts.JUST_NOTES.format(limit=limit)}"
        messages = [*conv.messages, {**ask, "content": again}]
    raise LLMError("brigit wrote no notes.")


def move_on(conv: Conversation, client: LLMClient, now=None) -> Conversation:
    """Condense this conversation and start the next. When brigit can't write its notes, the
    ones it had stay: the records themselves are never at risk."""
    try:
        condense(conv, client)
    except (LLMUnavailable, Cancelled, ShuttingDown):
        raise
    except LLMError as exc:
        logger.warning("Could not condense conversation %s: %s", conv.pk, exc)
    return start(now)


def warm_up(conv: Conversation, client: LLMClient) -> None:
    """Have brigit read a new conversation now, so the next message doesn't wait for it."""
    with _shown(Upkeep.Kind.PRIME, conv):
        reply = _chat(client, conv.messages[:-1], conv, 0, False)
    conv.warm = True
    said = reply.content.strip()
    if said and not reply.tool_calls:
        conv.messages = [*conv.messages[:-1], {"role": "assistant", "content": said}]
    conv.tokens = _tokens(client)
    # only while nothing has joined it
    Conversation.objects.filter(pk=conv.pk, turns=0).update(
        messages=conv.messages, tokens=conv.tokens, warm=True
    )


def _joined(conv: Conversation) -> tuple[int, int]:
    """How many messages of theirs joined it, and the tokens those added. Its size at the
    start isn't kept, so that is worked out from how much of the text came after."""
    logs = Job.objects.filter(conversation=conv).values("entry").distinct().count()
    length = [len(json.dumps(m, ensure_ascii=False)) for m in conv.messages]
    total = sum(length) + len(json.dumps(conv.tools, ensure_ascii=False))
    return logs, round(size(conv) * sum(length[OPENING:]) / total)


def average_day(now) -> int:
    """The tokens an average day adds: what one message adds, times how many are typed on a
    day with any, both over the last four weeks."""
    today = days.day_of(now)
    key = f"conversation:average-day:{today}"
    if (known := cache.get(key)) is not None:
        return known
    since, until = days.day_start(today - RECENT), days.day_start(today)
    joined = [_joined(c) for c in Conversation.objects.filter(last_at__gte=since, turns__gt=0)]
    logs, tokens = (sum(n) for n in zip(*joined, strict=True)) if joined else (0, 0)
    each = tokens / logs if logs >= 5 else USUAL_LOG
    typed = Entry.objects.filter(
        created_at__gte=since,
        created_at__lt=until,
        source__in=(Entry.Source.WEB, Entry.Source.API),
        cancelled_at__isnull=True,
    ).values_list("created_at", flat=True)
    dates = [days.day_of(at) for at in typed]
    average = round(each * len(dates) / max(1, len(set(dates))))
    cache.set(key, average, 86400)
    return average


def due(conv: Conversation, now) -> bool:
    """Whether to condense it now: it is quiet, and full or, on a new day, without room for
    an average day's messages."""
    # a few turns at least: with a small window even a new conversation is nearly full
    if conv.turns < 5 or now - conv.last_at < QUIET:
        return False
    left = _room() - size(conv)
    if left < 0:
        return True
    return days.day_of(conv.last_at) != days.day_of(now) and left < average_day(now)


def catch_up(conv: Conversation, client: LLMClient) -> None:
    """Have brigit read a running conversation again. Nothing of this joins it, so if brigit
    still remembered it, it only costs a few seconds."""
    ask = {"role": "user", "content": prompts.TALK_CATCH_UP}
    with _shown(Upkeep.Kind.PRIME, conv):
        _chat(client, [*conv.messages, ask], conv, len(conv.messages), False)


def idle(client: LLMClient, now=None) -> bool:
    """The worker has nothing to do: condense a conversation that is due, and have brigit
    read whatever the next message would otherwise wait for (Ben, 26 Dec): the first
    conversation, a new one, or all of it when Dagda or llama-server has restarted.
    Anything typed meanwhile waits for all of it (Ben, 26 Dec): it needs the same read."""
    now = now or timezone.now()
    if not on():
        return False
    if not _is_up(client):
        _brigit.has_read = False
        return False
    if cache.get(RETRY_KEY):
        return False
    conv = current()
    try:
        # rules only change when Dagda restarts, so there is no need to keep looking
        if conv is None or (not _brigit.has_read and _changed_rules(conv)):
            conv = move_on(conv, client, now) if conv and conv.turns else start(now)
        elif due(conv, now):
            condense(conv, client)
            conv = start(now)
        elif _brigit.has_read and (conv.warm or conv.turns):
            return False
        if conv.turns:
            catch_up(conv, client)
        else:
            warm_up(conv, client)
    except (Cancelled, ShuttingDown):
        return True
    except LLMError as exc:
        if isinstance(exc, LLMUnavailable) and not _is_up(client):
            return False  # it went down: looked at again as soon as it is back
        logger.warning("Could not condense or read the conversation: %s", exc)
        cache.set(RETRY_KEY, True, RETRY_S)
        return False
    return True

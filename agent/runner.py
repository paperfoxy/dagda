"""Running jobs: the analyse step and the per-task tool loop."""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import replace
from datetime import timedelta
from typing import Literal

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from pydantic import BaseModel, Field, ValidationError, model_validator

from agent import conversation, prompts, rules, whole
from agent import notes as notebook
from agent.amounts import told_before, typed_numbers
from agent.contract import ToolContext, ToolResult
from agent.dates import MONTHS, resolve_date
from agent.llm import (
    Cancelled,
    CancelWatch,
    LLMClient,
    LLMError,
    LLMUnavailable,
    RecordingClient,
    ToolCall,
)
from agent.registry import registry
from agent.schema import compact_schema
from dagda import days
from journal import queue
from journal.models import Clarification, Job, ToolCallLog

logger = logging.getLogger(__name__)

MAX_TASK_ROUNDS = 14  # each question can take two: the second look, then asking
MAX_TASKS = 8
MAX_QUESTIONS = 3  # ask_user calls per task, so a confused model can't keep asking
ASK_USER = "ask_user"
REMEMBER = "remember"
SUGGEST_RULE = "suggest_rule"
NOT_RECORDS = (ASK_USER, REMEMBER, SUGGEST_RULE, whole.OPEN)  # tools that save nothing to a tracker
MAX_CHOICES = 3  # earlier answers offered as buttons, before the estimate choice


class JobFailed(Exception):
    """A job cannot succeed as it stands; fail it without retrying."""


class NeedsInput(Exception):
    """The task asked the person a question; pause it until they answer."""


class AskUserArgs(BaseModel):
    model_config = {"extra": "forbid"}

    question: str = Field(min_length=1, description="One short question for the person")
    choices: list[str] = Field(
        default_factory=list,
        max_length=MAX_CHOICES + 1,
        description="Up to 3 choices from the records: answers the person gave before for "
        "the same thing, or a saved recipe as written. Leave empty if there are none; "
        "the last answer from your rules and a box for any answer are always shown",
    )


def _tracker_wanted(schema: dict) -> None:
    """Show `tracker` as required, so brigit names it. Without it the question still goes
    out (_about works out whose it is), rather than cost a round."""
    schema["required"] = [*schema.get("required", []), "tracker"]


MAX_AT_ONCE = 6  # prompts one ask_user call can open


class AskOneArgs(AskUserArgs):
    model_config = {"extra": "forbid", "json_schema_extra": _tracker_wanted}

    tracker: str = Field(
        default="",
        description="The tracker it is for. It decides the last button (Gym's is "
        '"Leave it blank", Meals\' is "Use your best estimate"). "" if it is for none',
    )


class AskAboutArgs(BaseModel):
    """ask_user for a whole message: one call opens a prompt per question, so each food
    whose label is needed can have its own (Ben, 23 Dec). One call with a list rather than
    several calls: small models send one call at a time, and Qwen's template pairs
    results with calls by order."""

    model_config = {"extra": "forbid"}

    questions: list[AskOneArgs] = Field(
        min_length=1,
        max_length=MAX_AT_ONCE,
        description="One question, or several that are each shown and answered on their own",
    )

    @model_validator(mode="before")
    @classmethod
    def _one(cls, data):
        """A lone question given flat, one tracker for them all, or plain text means the
        same."""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if "question" in data and "questions" not in data:
            one = {"question": data.pop("question")}
            if "choices" in data:
                one["choices"] = data.pop("choices")
            data["questions"] = [one]
        if isinstance(data.get("questions"), list):
            shared = {"tracker": data.pop("tracker")} if "tracker" in data else {}
            asked = [{"question": q} if isinstance(q, str) else q for q in data["questions"]]
            data["questions"] = [{**shared, **q} if isinstance(q, dict) else q for q in asked]
        return data


def ask_user_spec(args: type[AskUserArgs] = AskUserArgs) -> dict:
    return {
        "type": "function",
        "function": {
            "name": ASK_USER,
            "description": "Ask the person for details only they know. They answer when "
            "they next look, and you carry on with it then."
            if args is AskAboutArgs
            else "Ask the person one question when the task needs a detail only they know. "
            "The task pauses until they answer.",
            "parameters": compact_schema(args),
        },
    }


class RememberArgs(BaseModel):
    model_config = {"extra": "forbid"}

    phrase: str = Field(
        min_length=1,
        description='The words from the message, as typed (e.g. "the bike", "my usual bowl")',
    )
    meaning: str = Field(
        min_length=1,
        description='What they mean, from the answer, in a few words (e.g. "the stationary '
        'bike at the gym")',
    )


class RememberAboutArgs(RememberArgs):
    tracker: str = Field(
        default="",
        description="The tracker it is about. Meals, Water and Stock can keep an amount; "
        "the others keep names and meanings only",
    )


def remember_spec(args: type[RememberArgs] = RememberArgs) -> dict:
    return {
        "type": "function",
        "function": {
            "name": REMEMBER,
            "description": "Save what a word or phrase in the message means to the person, "
            "from their answer to a question, so it is never asked again.",
            "parameters": compact_schema(args),
        },
    }


class SuggestRuleArgs(BaseModel):
    model_config = {"extra": "forbid"}

    rule: str = Field(
        min_length=1,
        max_length=rules.MAX_LENGTH,
        description="The rule in one plain sentence, as you would want to read it",
    )
    why: str = Field(
        min_length=1,
        max_length=rules.MAX_LENGTH,
        description="What made you think of it, in one short sentence to them",
    )


def suggest_rule_spec() -> dict:
    return {
        "type": "function",
        "function": {
            "name": SUGGEST_RULE,
            "description": "Suggest a rule for how you handle their messages from now on, when "
            "you see something new that would be worth it. They get it as a yes or no question, "
            "and it counts once they agree. It saves nothing else and holds nothing up.",
            "parameters": compact_schema(SuggestRuleArgs),
        },
    }


# --- analyse ------------------------------------------------------------------


class PlannedTask(BaseModel):
    id: int = Field(ge=1, description="1, 2, 3...")
    tracker: str = Field(description="One tracker name from the list")
    mode: Literal["change", "ask"] = Field(description="change or ask")
    instruction: str = Field(min_length=1, description="One sentence with every detail needed")
    depends_on: list[int] = Field(
        default_factory=list, description="Ids of earlier tasks whose results this one needs"
    )


class Plan(BaseModel):
    # Required, so a reply without the list is invalid and gets asked again.
    tasks: list[PlannedTask] = Field(max_length=MAX_TASKS)
    # Only with an empty list: what the person might have meant. Not length-limited
    # here (extra guesses are dropped, never a reason to reject the reply).
    guesses: list[str] = Field(
        default_factory=list, description="With an empty task list: up to 3 guesses"
    )
    # Only after the person explained the entry: notes for next time. Checked one by
    # one (a bad note is dropped, never a reason to reject the plan).
    learned: list = Field(default_factory=list)


MAX_GUESSES = 3
MAX_GUESS_LEN = 80


_GUESS = re.compile(r"^(?:log|record)\b.*\(([^()]+)\)$", re.IGNORECASE)


def _tracker_aliases() -> dict[str, str]:
    """Names brigit might put in a guess's brackets, to the tracker's display name."""
    aliases: dict[str, str] = {}
    for tracker in registry.enabled():
        for name in (tracker.slug, tracker.name):
            name = name.casefold()
            aliases[name] = aliases[name.removesuffix("s")] = tracker.name
    return aliases


def clean_guesses(guesses: list[str]) -> list[str]:
    """Up to 3 distinct, short guesses, ready to be choice buttons. Only something a
    tracker can log counts: "Log <what> (<tracker>)". Lookups ("Find apples in meal
    history") and made-up trackers ("meal/shopping") are dropped, not shown. The
    brackets get the name the person sees ("Gym", not "exercise"); the analyse step
    reads either name when the guess comes back as the answer."""
    aliases = _tracker_aliases()
    out: list[str] = []
    for guess in guesses:
        guess = " ".join(str(guess).split())
        match = _GUESS.match(guess)
        if not match or len(guess) > MAX_GUESS_LEN:
            continue
        name = aliases.get(match.group(1).strip().casefold())
        if name is None:
            continue
        guess = f"{guess[: match.start(1) - 1].rstrip()} ({name})"
        if guess.casefold() not in {g.casefold() for g in out}:
            out.append(guess)
    return out[:MAX_GUESSES]


def entry_text(entry) -> str:
    """The entry's text, plus what the person said they meant if brigit asked."""
    answer = (
        Clarification.objects.filter(
            job__entry=entry, job__kind=Job.Kind.ANALYSE, status=Clarification.Status.ANSWERED
        )
        .order_by("-id")
        .values_list("answer", flat=True)
        .first()
    )
    return prompts.with_clarification(entry.text, answer) if answer else entry.text


def _now_text(now, *, brief: bool = False) -> str:
    """The time the entry was typed: a task that runs later (after a question, or a
    re-run) still reads "this morning" from that moment."""
    local = timezone.localtime(now)
    text = local.strftime("%A %d %B %Y, %H:%M ") + str(local.tzinfo)
    hour = days.start_hour()
    if not hour:
        return text
    day = days.day_of(local)
    if day != local.date():
        # 00:45 on Wednesday, "dinner at 7pm": brigit asked if that was Monday or tonight
        # (entry 134), so this says it with the actual dates.
        return (
            f"{text}. It is still the night of {day:%A %d %B}: days run {hour:02d}:00 to "
            f"{hour:02d}:00, so today is still {day:%A %d %B %Y}, for them and for your tools. "
            f'"Dinner at 7pm" was this evening, at 19:00 on {day:%A %d %B}: date "today" in a '
            f"tool. Only if they say yesterday is it {day - timedelta(days=1):%A %d %B}"
        )
    if brief:  # the conversation's rules say it once
        return text
    return text + (
        f". Days run {hour:02d}:00 to {hour:02d}:00: a time before {hour:02d}:00 belongs to "
        "the date of the evening before it"
    )


def _validate_plan(plan: Plan, slugs: set[str]) -> None:
    seen: set[int] = set()
    for task in plan.tasks:
        if task.id in seen:
            raise ValueError(f"Task id {task.id} is used twice.")
        if task.tracker not in slugs:
            raise ValueError(f"Task {task.id} uses unknown tracker {task.tracker!r}.")
        for dep in task.depends_on:
            if dep not in seen:
                raise ValueError(f"Task {task.id} depends on {dep}, which is not an earlier task.")
        seen.add(task.id)


def _tracker_line(tracker) -> str:
    named = f" ({tracker.name})" if tracker.name.casefold() != tracker.slug else ""
    line = f"- {tracker.slug}{named}: {tracker.description}"
    if tracker.analyse_hint:
        line += f" Splitting: {tracker.analyse_hint}"
    tools = ", ".join(tool.name for tool in tracker.tools())
    return f"{line} Tools: {tools}."


def _json_part(text: str) -> str:
    """The JSON object in a reply, without a ```json fence or words around it."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end < start:
        return text
    return text[start : end + 1]


def plan_schema(slugs) -> dict:
    """The Plan schema with tracker limited to the enabled trackers, so the
    model cannot invent one."""
    schema = compact_schema(Plan)
    schema["$defs"]["PlannedTask"]["properties"]["tracker"]["enum"] = sorted(slugs)
    return schema


def analyse_messages(
    text: str, when, notes: list | None = None, learn: bool = False
) -> tuple[list[dict], set[str]]:
    """The analyse prompt for a message typed at `when`, and the enabled tracker slugs.
    `notes`: what brigit learned before that matches the message (found here if None)."""
    if notes is None:
        notes = notebook.find(text)
    trackers = registry.enabled()
    trackers_text = "\n".join(_tracker_line(t) for t in trackers)
    messages = [
        {"role": "system", "content": prompts.ANALYSE_SYSTEM},
        {
            "role": "user",
            "content": prompts.analyse_user(
                now_text=_now_text(when),
                trackers_text=trackers_text,
                message=text,
                notes=notebook.block(notes, notebook.HEADER_ANALYSE),
                learn=learn,
            ),
        },
    ]
    return messages, {t.slug for t in trackers}


def run_route(job: Job, client: LLMClient, now=None) -> str:
    """The first step when one brigit handles the whole message (agent.whole): pick the
    trackers it might need. Nothing is reworded, and a bad pick isn't fatal: the task can
    open any tracker itself, and asks if it can't tell what was meant."""
    now = now or timezone.now()
    if not [t for t in registry.enabled() if not t.always_on]:
        raise JobFailed("No trackers are enabled: check DAGDA_TRACKERS in .env.")
    text = entry_text(job.entry)
    notes = notebook.find(text)
    messages = [
        {"role": "system", "content": prompts.route_system(whole.tracker_lines())},
        {
            "role": "user",
            "content": prompts.route_user(
                now_text=_now_text(job.entry.created_at or now),
                message=text,
                notes=notebook.block(notes, notebook.HEADER_ANALYSE),
            ),
        },
    ]
    route = whole.Route(trackers=[])
    for _attempt in range(2):
        raw = client.chat(messages, [], thinking=settings.LLM_THINKING_ANALYSE).content
        messages.append({"role": "assistant", "content": raw})
        try:
            route = whole.read_route(raw)
            break
        except ValueError as exc:
            messages.append({"role": "user", "content": f"That was not valid: {exc}. Reply again."})
    slugs = whole.in_order([*route.trackers, *whole.by_words(text)])
    with transaction.atomic():
        job.messages = messages
        job.save(update_fields=["messages", "updated_at"])
        Job.objects.create(
            entry=job.entry,
            kind=Job.Kind.TASK,
            parent=job,
            trackers=slugs,
            mode=route.mode,
            instruction="Your whole message",
            plan_ref=1,
            status=Job.Status.QUEUED,
        )
    return f"This is for {whole.names(slugs)}." if slugs else "Working out what it is about."


_QUESTION = re.compile(
    r"(?:how|what|when|where|which|who|why|did|do|does|am|is|are|was|were|have|has|can|could"
    r"|should|show|tell|list)(?:['’]?s)?\b",
    re.IGNORECASE,
)


def _straight_on(job: Job) -> str:
    """In a running conversation every tracker is there already, so nothing is picked."""
    Job.objects.create(
        entry=job.entry,
        kind=Job.Kind.TASK,
        parent=job,
        mode=Job.Mode.CHANGE,
        instruction="Your whole message",
        plan_ref=1,
        status=Job.Status.QUEUED,
    )
    return "Part of the conversation."


def run_analyse(job: Job, client: LLMClient, now=None) -> str:
    if settings.LLM_CONVERSATION:
        return _straight_on(job)
    if settings.LLM_WHOLE_MESSAGE:
        return run_route(job, client, now)
    now = now or timezone.now()
    # Asked once already (the answer is in the text now): never ask a second time.
    asked = job.clarifications.exists()
    text = entry_text(job.entry)
    notes = notebook.find(text)
    if notes:
        job.entry.notes_used.add(*notes)
    # Answered "What did you mean?": brigit also says what to remember for next time.
    learn = job.clarifications.filter(status=Clarification.Status.ANSWERED).exists()
    messages, slugs = analyse_messages(text, job.entry.created_at or now, notes, learn)
    if not [s for s in slugs if not getattr(registry.get(s), "always_on", False)]:
        raise JobFailed("No trackers are enabled: check DAGDA_TRACKERS in .env.")
    schema = plan_schema(slugs)
    thinking = settings.LLM_THINKING_ANALYSE

    plan: Plan | None = None
    checked_empty = False
    attempt = 0
    while True:
        # The JSON shape is always in the prompt; LLM_ANALYSE_SCHEMA also forces it
        # with a grammar (see settings for which models want that).
        if settings.LLM_ANALYSE_SCHEMA:
            raw = client.structured(messages, schema, thinking=thinking)
        else:
            raw = client.chat(messages, [], thinking=thinking).content
        messages.append({"role": "assistant", "content": raw})
        try:
            plan = Plan.model_validate_json(_json_part(raw))
            _validate_plan(plan, slugs)
        except (ValidationError, ValueError) as exc:
            plan = None
            attempt += 1
            if attempt == 2:
                job.messages = messages
                job.save(update_fields=["messages", "updated_at"])
                raise JobFailed(f"The model's task list was invalid twice: {exc}") from exc
            messages.append({"role": "user", "content": f"That was not valid: {exc}. Reply again."})
            continue
        # Guesses mean brigit read it and found nothing: a recheck only repeats them
        # and costs another 30 to 90 s on brigit.
        if plan.tasks or plan.guesses or checked_empty or not job.entry.text.strip():
            break
        # An empty list is rare and easy to get wrong silently: ask once more.
        checked_empty = True
        messages.append({"role": "user", "content": prompts.ANALYSE_EMPTY_CHECK})

    assert plan is not None
    if not plan.tasks and not asked and job.entry.text.strip():
        # Ben: nonsense to brigit is not "nothing to record". Ask what was meant,
        # with brigit's guesses as buttons; picking one reads the entry again.
        with transaction.atomic():
            Clarification.objects.create(
                job=job,
                question=prompts.UNCLEAR_QUESTION.format(text=job.entry.text.strip()[:80]),
                choices=clean_guesses(plan.guesses),
            )
            job.messages = messages
            job.save(update_fields=["messages", "updated_at"])
        raise NeedsInput("What did you mean?")
    with transaction.atomic():
        created: dict[int, Job] = {}
        for task in plan.tasks:
            child = Job.objects.create(
                entry=job.entry,
                kind=Job.Kind.TASK,
                parent=job,
                tracker=task.tracker,
                mode=task.mode,
                instruction=task.instruction,
                plan_ref=task.id,
                status=Job.Status.BLOCKED if task.depends_on else Job.Status.QUEUED,
            )
            child.depends_on.set([created[d] for d in task.depends_on])
            created[task.id] = child
        job.messages = messages
        job.save(update_fields=["messages", "updated_at"])
        if learn:
            _learn_from_plan(job, plan.learned)

    if not plan.tasks:
        return "Nothing to record."
    return f"Split into {len(plan.tasks)} task{'s' if len(plan.tasks) != 1 else ''}."


def _learn_from_plan(job: Job, learned: list) -> None:
    """Save the notes brigit wrote after the person explained an entry ("napped" = a
    nap, log it as sleep). One that fails a check is dropped quietly."""
    question = job.clarifications.filter(status=Clarification.Status.ANSWERED).last()
    if question is None:
        return
    aliases = {a: t for t in registry.enabled() for a in (t.slug, t.name.casefold())}
    said = f"{job.entry.text} {question.answer}"
    for item in learned[:2]:
        if not isinstance(item, dict):
            continue
        tracker = aliases.get(str(item.get("tracker", "")).strip().casefold())
        phrase, meaning = str(item.get("phrase", "")), str(item.get("meaning", ""))
        if tracker is None:
            continue
        # The phrase must be in what they typed, not only in their answer.
        if notebook.problem(phrase, meaning, tracker.slug, job.entry.text, notebook.numbers(said)):
            continue
        notebook.save(
            phrase=phrase,
            meaning=meaning,
            tracker=tracker.slug,
            entry=job.entry,
            question=question.question,
            answer=question.answer,
        )


# --- tasks --------------------------------------------------------------------


def _earlier_results(job: Job) -> str:
    """What earlier tasks did: their tools' own reports, which are exact, then the
    model's summary (which can be as short as "Logged.")."""
    lines = []
    for dep in job.depends_on.order_by("id"):
        lines.append(f"- Task {dep.plan_ref} ({dep.tracker}): {dep.result}")
        for message in dep.tool_calls.filter(ok=True).values_list("message", flat=True):
            lines.append(f"  - tool: {message}")
    return "\n".join(lines)


def _slugs(job: Job) -> list[str]:
    """The trackers whose tools this task has."""
    if job.conversation_id:
        return list(job.conversation.trackers)
    return list(job.trackers) if job.is_whole else [job.tracker]


def _about(job: Job, named: str) -> str:
    """The tracker a question or a note is about: the one brigit named if the task has
    it, else the only one (blank when it can't be told)."""
    if not job.is_whole:
        return job.tracker
    wanted = named.strip().casefold()
    slugs = _slugs(job)
    for slug in slugs:
        tracker = registry.get(slug)
        if tracker is not None and wanted in (slug, tracker.name.casefold()):
            return slug
    if len(slugs) == 1:
        return slugs[0]
    if wanted:
        return ""
    # not named: the one whose tools it was just using
    used = job.tool_calls.order_by("-id").values_list("tool", flat=True)
    return next((slug for name in used if (slug := registry.owner(name, slugs))), "")


DAY_CHECK = "Check the day"

# Words that point to an earlier day: then a date before today is what they said.
_EARLIER_DAY = re.compile(
    r"\b(?:yesterday|ago|(?:mon|tues|wednes|thurs|fri|satur|sun)day|mon|tues?|weds?"
    r"|thurs?|fri|sat|sun|\d{1,2}(?:st|nd|rd|th)|\d{1,2}/\d{1,2}|\d{4}-\d{2}-\d{2}"
    rf"|\d{{1,2}} (?:{'|'.join(m for name in MONTHS for m in (name, name[:3]))}))\b",
    re.IGNORECASE,
)


def _wrong_evening(ctx: ToolContext, tool, args: BaseModel) -> str:
    """Why a date looks a day early ("" if it doesn't). Typed at 00:54, "dinner at half 6"
    was this evening, but brigit thinks in calendar days and says "yesterday", which is the
    evening before that (entries 69, 114 and 134). Said once: it may know better."""
    if tool.kind != "write" or ctx.entry is None or not getattr(args, "date", None):
        return ""
    typed = ctx.entered_at
    if ctx.today == typed.date() or told_before(ctx, DAY_CHECK):
        return ""
    try:
        day = resolve_date(args.date, ctx.today)
    except ValueError:
        return ""  # the tool explains this better
    answers = ctx.job.clarifications.filter(status="answered") if ctx.job else []
    said = " ".join([entry_text(ctx.entry), *(a.answer for a in answers)])
    if day != ctx.today - timedelta(days=1) or _EARLIER_DAY.search(said):
        return ""
    return (
        f"{DAY_CHECK}: this is for {day:%A %d %B}. They typed it at {typed:%H:%M}, when for "
        f'them it was still {ctx.today:%A %d %B}, so this evening is date "today". Call the '
        "tool again with the day you mean."
    )


def _run_tool(job: Job, ctx: ToolContext, name: str, raw_args: str) -> ToolResult:
    started = time.monotonic()
    slug = registry.owner(name, _slugs(job))
    tool = registry.resolve(slug, job.mode, name)
    ctx = replace(ctx, tracker=slug)
    arguments: dict = {}
    if tool is None:
        result = ToolResult(False, f"Unknown tool {name!r}. Use only the tools you were given.")
    else:
        try:
            arguments = json.loads(raw_args or "{}")
            args = tool.args.model_validate(arguments)
        except json.JSONDecodeError as exc:
            result = ToolResult(False, f"Arguments were not valid JSON: {exc}")
        except ValidationError as exc:
            errors = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}"
                for e in exc.errors()
            )
            result = ToolResult(False, f"Invalid arguments: {errors}")
        else:
            try:
                with transaction.atomic():
                    doubt = _wrong_evening(ctx, tool, args)
                    result = ToolResult(False, doubt) if doubt else tool.handler(ctx, args)
                    if not result.ok:
                        transaction.set_rollback(True)
                    elif ctx.entry is not None:
                        # Mark what this task added, so stopping it undoes only its part.
                        for tracker in registry.all():
                            tracker.claim_records(ctx.entry, job)
                    if result.ok and tool.kind == "write" and job.conversation_id:
                        if slug not in job.trackers:  # for the entry page: what it was about
                            job.trackers = whole.in_order([*job.trackers, slug])
                            job.save(update_fields=["trackers", "updated_at"])
            except ValueError as exc:
                result = ToolResult(False, str(exc))
            except Exception as exc:  # a bug in a handler must not kill the job
                logger.exception("Tool %s failed", name)
                result = ToolResult(False, f"The tool crashed: {exc.__class__.__name__}: {exc}")
    ToolCallLog.objects.create(
        job=job,
        tool=name,
        arguments=arguments if isinstance(arguments, dict) else {"raw": raw_args},
        ok=result.ok,
        message=result.message,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return result


LOOKED = "Not sent yet"  # how every second look starts (prompts.SECOND_LOOK)


def _second_look(job: Job, slug: str) -> bool:
    """Whether this question goes back to brigit to check first: once per question."""
    tracker = registry.get(slug)
    if not settings.LLM_SECOND_LOOK or job.mode != Job.Mode.CHANGE:
        return False
    if tracker is None and not job.is_whole:
        return False
    if tracker is not None and not tracker.second_look:
        # Calendar's tools say exactly what to ask. With the whole message, brigit also
        # asks things of its own ("What date?"), and those are checked.
        last = job.tool_calls.order_by("-id").first()
        if not job.is_whole or (last is not None and ASK_USER in last.message):
            return False
    looks = job.tool_calls.filter(tool=ASK_USER, message__startswith=LOOKED).count()
    return looks <= _times_asked(job) < MAX_QUESTIONS


def _times_asked(job: Job) -> int:
    """How often the person was asked. Prompts opened together count once."""
    return job.clarifications.order_by().values("tool_call_id").distinct().count()


def _ask_user(job: Job, tool_call, fallback: str = prompts.ESTIMATE) -> tuple[ToolResult, str]:
    """Turn an ask_user call into questions in the inbox. Returns the tool result to send
    back now (only on a problem) and what was asked ("" if nothing was)."""
    started = time.monotonic()
    arguments: dict = {}
    asked = ""
    try:
        arguments = json.loads(tool_call.arguments or "{}")
        args = (AskAboutArgs if job.is_whole else AskUserArgs).model_validate(arguments)
    except (json.JSONDecodeError, ValidationError) as exc:
        result = ToolResult(False, f"Invalid arguments for ask_user: {exc}")
    else:
        items = args.questions if job.is_whole else [args]
        slugs = [_about(job, getattr(item, "tracker", "")) for item in items]
        if any(_second_look(job, slug) for slug in slugs):
            result = ToolResult(True, prompts.SECOND_LOOK)
        elif _times_asked(job) >= MAX_QUESTIONS:
            result = ToolResult(
                False,
                f"You have already asked {MAX_QUESTIONS} questions. Do the task with what "
                "you have, or say what is missing.",
            )
        else:
            # Earlier answers first, then the tracker's last button (estimate, or leave
            # it blank), which is always offered.
            for item, slug in zip(items, slugs, strict=True):
                tracker = registry.get(slug)
                # a tracker may end some questions its own way
                button = tracker.fallback_for(job, item.question)[0] if tracker else fallback
                last = {choice.casefold() for choice in (*prompts.FALLBACKS, button)}
                choices = [c.strip() for c in item.choices if c.strip()]
                choices = [c for c in choices if c.casefold() not in last][:MAX_CHOICES]
                Clarification.objects.create(
                    job=job,
                    question=item.question.strip(),
                    choices=[*choices, button],
                    tool_call_id=tool_call.id,
                )
                asked = f"{asked} / {item.question.strip()}".strip(" /")
            result = ToolResult(True, f"Asked: {asked}")
    ToolCallLog.objects.create(
        job=job,
        tool=ASK_USER,
        arguments=arguments if isinstance(arguments, dict) else {"raw": tool_call.arguments},
        ok=result.ok,
        message=result.message,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return result, asked


def _remember(job: Job, ctx: ToolContext, tool_call) -> ToolResult:
    """Save what the person's answer taught brigit (the remember tool): a note, or the
    tracker's own data (a water container's size)."""
    started = time.monotonic()
    arguments: dict = {}
    try:
        arguments = json.loads(tool_call.arguments or "{}")
        args = (RememberAboutArgs if job.is_whole else RememberArgs).model_validate(arguments)
    except (json.JSONDecodeError, ValidationError) as exc:
        result = ToolResult(False, f"Invalid arguments for remember: {exc}")
    else:
        answers = list(
            job.clarifications.filter(status=Clarification.Status.ANSWERED).order_by("id")
        )
        said = " ".join([entry_text(job.entry), *(a.answer for a in answers)])
        slug = _about(job, getattr(args, "tracker", ""))
        why = (
            "" if answers else "They haven't answered a question yet, so there's nothing to learn."
        )
        why = why or notebook.problem(args.phrase, args.meaning, slug, said, typed_numbers(ctx))
        if why:
            result = ToolResult(False, why)
        else:
            tracker = registry.get(slug)
            kept = tracker.learn(args.phrase, args.meaning) if tracker else None
            if kept:
                result = ToolResult(True, kept)
            else:
                last = answers[-1] if answers else None
                note = notebook.save(
                    phrase=args.phrase,
                    meaning=args.meaning,
                    tracker=slug,
                    entry=job.entry,
                    question=last.question if last else "",
                    answer=last.answer if last else "",
                )
                result = ToolResult(True, f"Remembered: “{note.phrase}” means {note.meaning}.")
    ToolCallLog.objects.create(
        job=job,
        tool=REMEMBER,
        arguments=arguments if isinstance(arguments, dict) else {"raw": tool_call.arguments},
        ok=result.ok,
        message=result.message,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return result


def _suggest_rule(job: Job, tool_call) -> ToolResult:
    started = time.monotonic()
    arguments: dict = {}
    try:
        arguments = json.loads(tool_call.arguments or "{}")
        args = SuggestRuleArgs.model_validate(arguments)
    except (json.JSONDecodeError, ValidationError) as exc:
        result = ToolResult(False, f"Invalid arguments for suggest_rule: {exc}")
    else:
        result = rules.suggest(args.rule, args.why, job.entry)
    ToolCallLog.objects.create(
        job=job,
        tool=SUGGEST_RULE,
        arguments=arguments if isinstance(arguments, dict) else {"raw": tool_call.arguments},
        ok=result.ok,
        message=result.message,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return result


def _task_tools(job: Job) -> list[dict]:
    if job.conversation_id:
        return job.conversation.tools
    specs = [spec for slug in _slugs(job) for spec in registry.tool_specs(slug, job.mode)]
    if job.is_whole:
        specs.append(ask_user_spec(AskAboutArgs))
        if len(job.trackers) < len(registry.enabled()):
            specs.append(whole.open_spec())
    else:
        specs.append(ask_user_spec())
    if job.mode == Job.Mode.CHANGE:
        # Always listed, though it only works once there's an answer to learn from (Ben,
        # 7 Dec: never ask twice). Tools come first in the prompt, so adding it after an
        # answer made brigit read everything again: 11,000 tokens, 15 minutes (23 Dec).
        specs.append(remember_spec(RememberAboutArgs if job.is_whole else RememberArgs))
        if job.is_whole:
            specs.append(suggest_rule_spec())
    return specs


def _whole_messages(job: Job, ctx: ToolContext, now) -> list[dict]:
    """The prompt for a task that handles the whole message (agent.whole)."""
    text = entry_text(job.entry)
    notes = notebook.find(text)
    if notes:
        job.entry.notes_used.add(*notes)
    return [
        {"role": "system", "content": whole.system(job)},
        {
            "role": "user",
            "content": whole.user(
                job,
                ctx,
                text=text,
                now_text=_now_text(job.entry.created_at or now),
                notes=notebook.block(notes, notebook.HEADER_TASK),
            ),
        },
    ]


def run_task(job: Job, client: LLMClient, now=None) -> str:
    now = now or timezone.now()
    tracker = registry.get(job.tracker)
    if tracker is None and not job.is_whole:
        raise JobFailed(f"Tracker {job.tracker!r} is not enabled.")
    ctx = ToolContext(now=timezone.localtime(now), entry=job.entry, job=job)
    if job.conversation_id and not conversation.on():
        _leave_conversation(job, ctx, now)
    if job.conversation_id or (job.is_whole and conversation.on() and not job.messages):
        return _run_in_conversation(job, client, ctx, now)
    if job.messages:
        # A retry after the LLM went away: carry on from the saved conversation so
        # tools that already ran are not run twice.
        messages = list(job.messages)
        successes = list(
            job.tool_calls.filter(ok=True)
            .exclude(tool__in=NOT_RECORDS)
            .order_by("id")
            .values_list("message", flat=True)
        )
        rounds_done = sum(1 for m in messages if m.get("role") == "assistant")
        return _task_loop(job, client, ctx, messages, successes, rounds_done)
    if job.is_whole:
        return _task_loop(job, client, ctx, _whole_messages(job, ctx, now), [], 0)
    text = entry_text(job.entry)
    notes = notebook.find(text, job.tracker)
    if notes:
        job.entry.notes_used.add(*notes)
    messages = [
        {
            "role": "system",
            "content": prompts.task_system(
                name=tracker.name,
                mode=job.mode,
                guidance=tracker.guidance_for(job.mode),
                fallback=tracker.fallback_for(job)[0],
                fallback_rule=tracker.fallback_for(job)[1],
                dates=tracker.date_words,
            ),
        },
        {
            "role": "user",
            "content": prompts.task_user(
                now_text=_now_text(job.entry.created_at or now),
                message=text,
                instruction=job.instruction,
                mode=job.mode,
                context=tracker.context(ctx),
                earlier=_earlier_results(job),
                notes=notebook.block(notes, notebook.HEADER_TASK),
            ),
        },
    ]
    return _task_loop(job, client, ctx, messages, [], 0)


def _leave_conversation(job: Job, ctx: ToolContext, now) -> None:
    """LLM_CONVERSATION was switched off while this waited for an answer or for brigit:
    carry on with it as a message of its own (agent.whole)."""
    job.conversation = None
    if job.messages:
        system, start = _whole_messages(job, ctx, now)
        first, *rest = job.messages
        start["content"] += f"\n\n{first['content']}"
        job.messages = [system, start, *rest]
    job.save(update_fields=["conversation", "messages", "updated_at"])


def _run_in_conversation(job: Job, client: LLMClient, ctx: ToolContext, now) -> str:
    """A whole message as the next part of the running conversation (agent.conversation).
    What brigit said joins it when the task pauses for a question or ends. A task that
    stops half way (brigit is down, or it was cancelled) leaves nothing behind."""
    conv = conversation.ready(client, now)
    job.conversation = conv
    if job.messages:  # an answer came, or brigit was away
        messages = conversation.with_news(conv, job, ctx)
    else:
        text = entry_text(job.entry)
        notes = notebook.find(text)
        if notes:
            job.entry.notes_used.add(*notes)
        messages = [
            conversation.turn(
                conv,
                job,
                ctx,
                text=text,
                now_text=_now_text(job.entry.created_at or now, brief=True),
                notes=notebook.block(notes, notebook.HEADER_TASK),
            )
        ]
    job.messages = messages
    job.save(update_fields=["conversation", "messages", "updated_at"])
    successes = [
        call.message
        for call in job.tool_calls.filter(ok=True).exclude(tool__in=NOT_RECORDS).order_by("id")
    ]
    rounds_done = sum(1 for m in messages if m.get("role") == "assistant")
    line = conversation.InConversation(client, conv, job, now)
    try:
        result = _task_loop(job, line, ctx, messages, successes, rounds_done)
    except LLMUnavailable:
        raise
    except (JobFailed, NeedsInput, LLMError):
        line.join()
        raise
    line.join()
    return result


def saved_anything(job: Job) -> bool:
    """Whether a tool that changes data worked in this task (lookups don't count)."""
    return any(
        call.ok
        and call.tool not in NOT_RECORDS
        and not any(registry.is_read(slug, call.tool) for slug in _slugs(job))
        for call in job.tool_calls.all()
    )


def _left_blank(job: Job) -> bool:
    """Whether the person chose "Leave it blank", so saving nothing is what they want."""
    answers = job.clarifications.filter(status=Clarification.Status.ANSWERED)
    blank = prompts.LEAVE_BLANK.casefold()
    return any(a.strip().casefold() == blank for a in answers.values_list("answer", flat=True))


def answered(job: Job) -> bool:
    return job.clarifications.filter(status=Clarification.Status.ANSWERED).exists()


def _must_save(job: Job) -> bool:
    return job.mode == Job.Mode.CHANGE and not saved_anything(job) and not _left_blank(job)


def _open_tracker(job: Job, ctx: ToolContext, tool_call) -> ToolResult:
    started = time.monotonic()
    result, arguments = whole.open_tracker(job, ctx, tool_call.arguments)
    ToolCallLog.objects.create(
        job=job,
        tool=whole.OPEN,
        arguments=arguments if isinstance(arguments, dict) else {"raw": tool_call.arguments},
        ok=result.ok,
        message=result.message,
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    return result


def _needs_check(job: Job, messages: list[dict]) -> bool:
    """Whether brigit should compare what it saved with the message before finishing: once
    per whole-message task that saved something and holds enough to get wrong."""
    return (
        job.is_whole
        and job.mode == Job.Mode.CHANGE
        and saved_anything(job)
        and whole.worth_checking(job.entry.text)
        and not any(
            m.get("role") == "user" and m["content"].startswith(prompts.CHECKING) for m in messages
        )
    )


def _said_before_check(messages: list[dict], said: str) -> str:
    """What to show as the result. The check is answered with "OK" when all is well, so
    then it's what brigit said before the check, not its working ("... matches. OK")."""
    if not re.search(r"(?:^|[\s*\"'])ok(?:ay)?[.!*\"'\s]*$", said, re.IGNORECASE):
        return said
    for n, message in enumerate(messages):
        if message.get("role") == "user" and message["content"].startswith(prompts.CHECKING):
            looked = {
                c["function"]["name"] for m in messages[n:] for c in m.get("tool_calls") or []
            }
            if all(
                any(registry.is_read(t.slug, name) for t in registry.enabled()) for name in looked
            ):
                return (messages[n - 1].get("content") or "").strip()
    return ""  # it fixed something first: what the tools said is the better account


MAX_SAME = 5  # the same refusal this many times running: more rounds won't help


def _same_again(job: Job) -> int:
    """How many times running the last tool call was refused in the same words."""
    last, count = None, 0
    for call in job.tool_calls.order_by("-id")[: MAX_SAME + 1]:
        if call.ok or (last and (call.tool, call.message) != last):
            break
        last = (call.tool, call.message)
        count += 1
    return count


def _unsent_question(job: Job) -> bool:
    """Whether brigit's last step was a question it was asked to look over and never sent."""
    last = job.tool_calls.order_by("-id").first()
    return last is not None and last.tool == ASK_USER and last.message.startswith(LOOKED)


# "I've asked how much rice you had", when the question never went out.
_SAYS_ASKED = re.compile(
    r"\b(?:i(?:'ve| have|'ll| will)?(?: just| already)? ask(?:ed)?\b|asked you\b"
    r"|wait(?:ing)? (?:for|on) your (?:answer|reply))",
    re.IGNORECASE,
)


def _says_asked(said: str) -> bool:
    return bool(_SAYS_ASKED.search(said.replace("’", "'")))


def _held_question(job: Job, said: str) -> ToolCall | None:
    """The question brigit was asked to look over, as a call that sends it, when its reply
    shows that it still wants the answer. In 22 of 74 replayed messages (28 Dec) it said "I've
    asked..." instead of calling again, so the question was lost and the food with it."""
    if not job.is_whole or not _unsent_question(job):
        return None
    if "?" not in said and not _says_asked(said):
        return None
    held = job.tool_calls.order_by("-id").first()
    return ToolCall(id=f"held{held.pk}", name=ASK_USER, arguments=json.dumps(held.arguments))


def _task_loop(job, client, ctx, messages, successes, rounds_done) -> str:
    last_error = ""
    max_rounds = whole.MAX_ROUNDS if job.is_whole else MAX_TASK_ROUNDS
    tools = _task_tools(job)
    for _round in range(rounds_done, max_rounds):
        queue.heartbeat(job)
        # kept with the check or reminder just added, so a retry asks the same thing
        job.messages = messages
        job.save(update_fields=["messages", "updated_at"])
        reply = client.chat(messages, tools, thinking=settings.LLM_THINKING_TASKS)
        if not reply.tool_calls and (held := _held_question(job, reply.content)):
            reply = replace(reply, tool_calls=[held])
        messages.append(reply.as_message())
        if not reply.tool_calls:
            job.messages = messages
            job.save(update_fields=["messages", "updated_at"])
            if _must_save(job):
                said = " ".join(reply.content.split())
                talk = bool(job.conversation_id)
                ask = prompts.TALK_NOTHING_SAVED if talk else prompts.NOTHING_SAVED
                nudge = {"role": "user", "content": ask}
                unasked = {"role": "user", "content": prompts.QUESTION_NOT_SENT}
                if job.is_whole and not _times_asked(job):
                    # It says it asked, but no question went out. Never let that end as done.
                    if unasked in messages:
                        claim = messages[messages.index(unasked) - 1].get("content") or ""
                        raise JobFailed(
                            "Nothing was logged. brigit needed to ask something, but its "
                            f"question never went out. It said: {' '.join(claim.split())}"
                        )
                    if _says_asked(said):
                        messages.append(unasked)
                        continue
                if talk and nudge in messages and said.upper().startswith("ALREADY"):
                    job.mode = Job.Mode.ASK  # nothing to change
                    job.save(update_fields=["mode", "updated_at"])
                    before = (messages[messages.index(nudge) - 1].get("content") or "").strip()
                    return f"{before} (Nothing new was saved.)".strip()
                if talk and nudge in messages and said.upper().startswith("ANSWERED"):
                    job.mode = Job.Mode.ASK  # it was a question, and this is its answer
                    job.save(update_fields=["mode", "updated_at"])
                    answer = (messages[messages.index(nudge) - 1].get("content") or "").strip()
                    # Said plainly, in case it was something to log after all.
                    asked = "?" in job.entry.text or _QUESTION.match(job.entry.text.strip())
                    return answer if asked else f"{answer} (Nothing was saved.)".strip()
                if nudge not in messages:
                    messages.append(nudge)
                    continue
                if said and job.is_whole and answered(job):
                    return said  # they were asked, so ending with nothing saved is no surprise
                raise JobFailed(f"Nothing was logged. brigit said: {said or '(nothing)'}")
            unsent = {"role": "user", "content": prompts.QUESTION_NOT_SENT}
            if (
                job.is_whole
                and job.mode == Job.Mode.CHANGE
                and messages[-2] != unsent
                and _unsent_question(job)
                and ("?" in reply.content or not whole.saved_lines(job.entry))
            ):
                # It wrote its question as a reply, where they can't answer it. With only
                # the food's nutrition saved this ended as "done" (entry 126).
                messages.append(unsent)
                continue
            if _needs_check(job, messages):
                check = whole.check(job, entry_text(job.entry))
                messages.append({"role": "user", "content": check})
                continue
            summary = _said_before_check(messages, reply.content.strip()) or "; ".join(successes)
            if not summary:
                raise JobFailed("The model finished without doing anything.")
            return summary
        made = messages[-1]
        asked = None
        stuck = False
        for n, tool_call in enumerate(reply.tool_calls):
            if asked is not None:
                # Calls after a question are dropped unrun: the answer must be the last
                # result, because Qwen's chat template pairs results with calls by order,
                # not id. The model makes them again once it has the answer.
                made["tool_calls"] = made["tool_calls"][:n]
                break
            if tool_call.name == REMEMBER:
                result = _remember(job, ctx, tool_call)
            elif tool_call.name == SUGGEST_RULE and job.is_whole:
                result = _suggest_rule(job, tool_call)
            elif tool_call.name == whole.OPEN and job.is_whole:
                result = _open_tracker(job, ctx, tool_call)
                tools = _task_tools(job)
            elif tool_call.name == ASK_USER:
                tracker = registry.get(job.tracker)
                fallback = tracker.fallback_for(job)[0] if tracker else prompts.ESTIMATE
                if job.is_whole:  # a question about no tracker: there is nothing to estimate
                    fallback = prompts.NOTHING_TO_LOG
                result, sent = _ask_user(job, tool_call, fallback)
                if sent:
                    asked = sent
                    continue  # its result is the person's answer, added when they reply
            else:
                result = _run_tool(job, ctx, tool_call.name, tool_call.arguments)
                if result.ok:
                    successes.append(result.message)
            if not result.ok:
                last_error = result.message
                same = _same_again(job)
                stuck = same >= MAX_SAME
                if same > 1:
                    # Told "give grams", brigit sent the same call 16 times (entry 6).
                    result = replace(
                        result, message=result.message + prompts.SAME_AGAIN.format(n=same)
                    )
            told = result.for_model()
            if tool_call.name == ASK_USER and result.message.startswith(LOOKED):
                told["ok"] = False  # nothing went out, whatever the log calls it
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": json.dumps(told, ensure_ascii=False),
                }
            )
        job.messages = messages
        job.save(update_fields=["messages", "updated_at"])
        if asked is not None:
            raise NeedsInput(asked)
        if stuck:
            break

    if successes and not _must_save(job):
        unsure = " Stopped before the end, so part of the message may be missing."
        return "; ".join(successes) + (unsure if job.is_whole else "")
    detail = f" Last error: {last_error}" if last_error else ""
    rounds = sum(1 for m in messages if m.get("role") == "assistant")
    raise JobFailed(f"No result after {rounds} rounds.{detail}")


# --- dispatch -----------------------------------------------------------------


def run_job(job: Job, client: LLMClient) -> None:
    """Run one claimed job and record the outcome. LLMUnavailable propagates
    to the worker, which retries with backoff. A job stopped by the person (or whose
    entry was cancelled) ends as cancelled, however far it got."""

    def cancelled() -> bool:
        """Stopped on its own, or its whole entry cancelled."""
        return Job.objects.filter(
            Q(cancelled_at__isnull=False) | Q(entry__cancelled_at__isnull=False), pk=job.pk
        ).exists()

    if settings.LLM_LOG_CALLS:
        client = RecordingClient(client, job)
    client = CancelWatch(client, cancelled)
    try:
        if job.kind == Job.Kind.ANALYSE:
            result = run_analyse(job, client)
        else:
            result = run_task(job, client)
    except Cancelled:
        queue.stop_cancelled(job)
        return
    except LLMUnavailable:
        if cancelled():  # brigit was down anyway; no point retrying a cancelled job
            queue.stop_cancelled(job)
            return
        raise
    except (JobFailed, NeedsInput, LLMError) as exc:
        outcome = exc
    else:
        outcome = None
    if cancelled():  # the stop came after brigit's last reply
        queue.stop_cancelled(job)
        return
    if isinstance(outcome, NeedsInput):
        queue.wait_for_answer(job)
    elif outcome is not None:
        queue.fail(job, str(outcome))
    else:
        queue.complete(job, result)
    if cancelled():  # pressed in the moment between the check above and the save
        job.refresh_from_db(fields=["cancelled_at"])
        queue.stop_cancelled(job)

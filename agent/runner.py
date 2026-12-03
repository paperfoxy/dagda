"""Running jobs: the analyse step and the per-task tool loop."""

from __future__ import annotations

import json
import logging
import time
from typing import Literal

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, Field, ValidationError

from agent import prompts
from agent.contract import ToolContext, ToolResult
from agent.llm import LLMClient, LLMError, LLMUnavailable, RecordingClient
from agent.registry import registry
from journal import queue
from journal.models import Job, ToolCallLog

logger = logging.getLogger(__name__)

MAX_TASK_ROUNDS = 4
MAX_TASKS = 8


class JobFailed(Exception):
    """A job cannot succeed as it stands; fail it without retrying."""


# --- analyse ------------------------------------------------------------------


class PlannedTask(BaseModel):
    id: int = Field(ge=1)
    tracker: str
    mode: Literal["log", "ask"]
    instruction: str = Field(min_length=1)
    depends_on: list[int] = Field(default_factory=list)


class Plan(BaseModel):
    tasks: list[PlannedTask] = Field(default_factory=list, max_length=MAX_TASKS)


def _now_text(now) -> str:
    local = timezone.localtime(now)
    return local.strftime("%A %d %B %Y, %H:%M ") + str(local.tzinfo)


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


def run_analyse(job: Job, client: LLMClient, now=None) -> str:
    now = now or timezone.now()
    trackers = registry.enabled()
    slugs = {t.slug for t in trackers}
    trackers_text = "\n".join(
        f"- {t.slug}: {t.description} Can: {', '.join(tool.name for tool in t.tools())}."
        for t in trackers
    )
    messages = [
        {"role": "system", "content": prompts.ANALYSE_SYSTEM},
        {
            "role": "user",
            "content": prompts.analyse_user(
                now_text=_now_text(now), trackers_text=trackers_text, message=job.entry.text
            ),
        },
    ]
    schema = Plan.model_json_schema()
    thinking = settings.LLM_THINKING_ANALYSE

    plan: Plan | None = None
    for attempt in range(2):
        raw = client.structured(messages, schema, thinking=thinking)
        messages.append({"role": "assistant", "content": raw})
        try:
            plan = Plan.model_validate_json(raw)
            _validate_plan(plan, slugs)
            break
        except (ValidationError, ValueError) as exc:
            plan = None
            if attempt == 1:
                job.messages = messages
                job.save(update_fields=["messages", "updated_at"])
                raise JobFailed(f"The model's task list was invalid twice: {exc}") from exc
            messages.append({"role": "user", "content": f"That was not valid: {exc}. Reply again."})

    assert plan is not None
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

    if not plan.tasks:
        return "Nothing to record."
    return f"Split into {len(plan.tasks)} task{'s' if len(plan.tasks) != 1 else ''}."


# --- tasks --------------------------------------------------------------------


def _earlier_results(job: Job) -> str:
    lines = [
        f"- Task {dep.plan_ref} ({dep.tracker}): {dep.result}"
        for dep in job.depends_on.order_by("id")
    ]
    return "\n".join(lines)


def _run_tool(job: Job, ctx: ToolContext, name: str, raw_args: str) -> ToolResult:
    started = time.monotonic()
    tool = registry.resolve(job.tracker, job.mode, name)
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
                    result = tool.handler(ctx, args)
                    if not result.ok:
                        transaction.set_rollback(True)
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


def run_task(job: Job, client: LLMClient, now=None) -> str:
    now = now or timezone.now()
    tracker = registry.get(job.tracker)
    if tracker is None:
        raise JobFailed(f"Tracker {job.tracker!r} is not enabled.")
    ctx = ToolContext(now=timezone.localtime(now), entry=job.entry, job=job)
    tools = registry.tool_specs(job.tracker, job.mode)
    guidance = f"\n{tracker.guidance.strip()}" if tracker.guidance else ""
    if job.messages:
        # A retry after the LLM went away: carry on from the saved conversation so
        # tools that already ran are not run twice.
        messages = list(job.messages)
        successes = list(
            job.tool_calls.filter(ok=True).order_by("id").values_list("message", flat=True)
        )
        rounds_done = sum(1 for m in messages if m.get("role") == "assistant")
        return _task_loop(job, client, ctx, tools, messages, successes, rounds_done)
    messages = [
        {
            "role": "system",
            "content": prompts.TASK_SYSTEM.format(name=tracker.name, guidance=guidance),
        },
        {
            "role": "user",
            "content": prompts.task_user(
                now_text=_now_text(now),
                message=job.entry.text,
                instruction=job.instruction,
                mode=job.mode,
                context=tracker.context(ctx),
                earlier=_earlier_results(job),
            ),
        },
    ]
    return _task_loop(job, client, ctx, tools, messages, [], 0)


def _task_loop(job, client, ctx, tools, messages, successes, rounds_done) -> str:
    for _round in range(rounds_done, MAX_TASK_ROUNDS):
        queue.heartbeat(job)
        reply = client.chat(messages, tools, thinking=settings.LLM_THINKING_TASKS)
        messages.append(reply.as_message())
        if not reply.tool_calls:
            job.messages = messages
            job.save(update_fields=["messages", "updated_at"])
            summary = reply.content.strip() or "; ".join(successes)
            if not summary:
                raise JobFailed("The model finished without doing anything.")
            return summary
        for tool_call in reply.tool_calls:
            result = _run_tool(job, ctx, tool_call.name, tool_call.arguments)
            if result.ok:
                successes.append(result.message)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": json.dumps(result.for_model()),
                }
            )
        job.messages = messages
        job.save(update_fields=["messages", "updated_at"])

    if successes:
        return "; ".join(successes)
    raise JobFailed(f"No result after {MAX_TASK_ROUNDS} rounds.")


# --- dispatch -----------------------------------------------------------------


def run_job(job: Job, client: LLMClient) -> None:
    """Run one claimed job and record the outcome. LLMUnavailable propagates
    to the worker, which retries with backoff."""
    if settings.LLM_LOG_CALLS:
        client = RecordingClient(client, job)
    try:
        if job.kind == Job.Kind.ANALYSE:
            result = run_analyse(job, client)
        else:
            result = run_task(job, client)
    except JobFailed as exc:
        queue.fail(job, str(exc))
        return
    except LLMUnavailable:
        raise
    except LLMError as exc:
        queue.fail(job, str(exc))
        return
    queue.complete(job, result)

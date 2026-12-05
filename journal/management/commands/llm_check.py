"""Check what brigit does with the analyse prompt, after a model or llama.cpp change.

    uv run python manage.py llm_check "2 eggs and toast for breakfast"
    uv run python manage.py llm_check --quick "bowl o soop"
    uv run python manage.py llm_check --last 3

It sends the real analyse prompt a few ways and prints what came back, so a
model that answers {"tasks": []} shows which part is to blame (on 5 Dec, Qwen4
did that only with the schema grammar and thinking off: set LLM_ANALYSE_SCHEMA by
which of A and B works and is faster). An empty list from the way Dagda sends it
gets the same recheck Dagda does (none when it came with guesses), and the guess
buttons Dagda would show are printed.
--quick sends only the way Dagda sends it now (C with thinking on can take minutes).
Nothing is saved.
"""

from __future__ import annotations

import time

import requests
from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from agent import prompts
from agent.llm import LlamaCppClient
from agent.runner import Plan, _json_part, analyse_messages, clean_guesses, plan_schema


def _short(text: str, limit: int = 600) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + f"... ({len(text)} chars)"


class Command(BaseCommand):
    help = "Send the analyse prompt to the LLM a few ways and print the replies."

    def add_arguments(self, parser):
        parser.add_argument("message", nargs="?", default="2 eggs and toast for breakfast")
        parser.add_argument(
            "--last", type=int, default=0, help="Print the last N logged analyse calls instead."
        )
        parser.add_argument(
            "--quick", action="store_true", help="Only send it the way Dagda sends it now."
        )

    def handle(self, *args, message: str, last: int, quick: bool = False, **options):
        if last:
            self._print_logged(last)
            return
        base = settings.LLM_BASE_URL.rstrip("/")
        self._print_server(base)
        messages, slugs = analyse_messages(message, timezone.now())
        self.stdout.write(f"Enabled trackers: {', '.join(sorted(slugs)) or 'NONE'}")
        if not slugs:
            self.stdout.write("No trackers enabled: check DAGDA_TRACKERS in .env.")
            return
        schema = plan_schema(slugs)
        client = LlamaCppClient(base, settings.LLM_MODEL, settings.LLM_TIMEOUT_S)
        on = settings.LLM_ANALYSE_SCHEMA

        def current(msgs):
            if on:
                return client.structured(msgs, schema, thinking=False)
            return client.chat(msgs, [], thinking=False).content

        variants = [
            (
                "A. Schema grammar, thinking off (LLM_ANALYSE_SCHEMA=true)"
                + (" <- what Dagda sends now" if on else ""),
                lambda: client.structured(messages, schema, thinking=False),
            ),
            (
                "B. JSON in the prompt only, thinking off (LLM_ANALYSE_SCHEMA=false)"
                + ("" if on else " <- what Dagda sends now"),
                lambda: client.chat(messages, [], thinking=False).content,
            ),
            (
                "C. Thinking on (LLM_THINKING_ANALYSE=true)",
                lambda: (
                    client.structured(messages, schema, thinking=True)
                    if on
                    else client.chat(messages, [], thinking=True).content
                ),
            ),
        ]
        if quick:
            variants = [variants[0] if on else variants[1]]
        for title, send in variants:
            self.stdout.write(f"\n== {title}")
            started = time.monotonic()
            try:
                content = send()
            except Exception as exc:  # show every failure, keep going
                self.stdout.write(f"   ERROR {type(exc).__name__}: {exc}")
                continue
            raw = client.last_response or {}
            reply = (raw.get("choices") or [{}])[0].get("message") or {}
            usage = raw.get("usage") or {}
            self.stdout.write(
                f"   {time.monotonic() - started:.1f}s, prompt {usage.get('prompt_tokens')} "
                f"tokens, reply {usage.get('completion_tokens')} tokens, "
                f"finish {(raw.get('choices') or [{}])[0].get('finish_reason')}"
            )
            self.stdout.write(f"   content: {_short(content)}")
            if reply.get("reasoning_content"):
                self.stdout.write(f"   reasoning: {_short(reply['reasoning_content'])}")
            if "<- what Dagda sends now" in title:
                self._recheck(messages, content, current)

    def _recheck(self, messages, content, send) -> None:
        """Follow an empty list the way Dagda does: recheck once, then show the
        question and guess buttons it would raise."""
        try:
            plan = Plan.model_validate_json(_json_part(content))
        except Exception:
            return
        if plan.tasks:
            return
        if plan.guesses:  # Dagda skips the recheck then: it only repeats them
            buttons = clean_guesses(plan.guesses)
            self.stdout.write(f"   Dagda would ask what you meant, buttons: {buttons}")
            return
        self.stdout.write("   empty list, no guesses: sending the recheck Dagda sends")
        msgs = [
            *messages,
            {"role": "assistant", "content": content},
            {"role": "user", "content": prompts.ANALYSE_EMPTY_CHECK},
        ]
        try:
            content = send(msgs)
            plan = Plan.model_validate_json(_json_part(content))
        except Exception as exc:
            self.stdout.write(f"   recheck ERROR {type(exc).__name__}: {exc}")
            return
        self.stdout.write(f"   recheck content: {_short(content)}")
        if not plan.tasks:
            buttons = clean_guesses(plan.guesses)
            self.stdout.write(f"   Dagda would ask what you meant, buttons: {buttons}")

    def _print_server(self, base: str) -> None:
        root = base[:-3] if base.endswith("/v1") else base
        try:
            props = requests.get(root + "/props", timeout=10).json()
        except Exception as exc:
            self.stdout.write(f"Could not read {root}/props: {exc}")
            return
        template = props.get("chat_template") or ""
        settings_ = props.get("default_generation_settings") or {}
        self.stdout.write(f"Model: {props.get('model_path')}")
        self.stdout.write(
            f"Context per slot: {settings_.get('n_ctx')}, slots: {props.get('total_slots')}"
        )
        self.stdout.write(
            f"Template mentions enable_thinking: {'enable_thinking' in template}, "
            f"reasoning_effort: {'reasoning_effort' in template}"
        )
        self.stdout.write(f"Server build: {props.get('build_info')}")

    def _print_logged(self, count: int) -> None:
        from journal.models import LLMCallLog

        logs = LLMCallLog.objects.filter(job__kind="analyse").order_by("-id")[:count]
        for log in logs:
            self.stdout.write(f"\n== Call {log.id}, job {log.job_id}, {log.created_at:%d %b %H:%M}")
            self.stdout.write(f"   entry: {_short(log.job.entry.text, 200)}")
            self.stdout.write(
                f"   {log.duration_ms} ms, prompt {log.prompt_tokens}, "
                f"reply {log.completion_tokens}"
            )
            self.stdout.write(f"   content: {_short(log.content)}")
            if log.reasoning:
                self.stdout.write(f"   reasoning: {_short(log.reasoning)}")
            if log.error:
                self.stdout.write(f"   error: {log.error}")
            choice = ((log.response or {}).get("choices") or [{}])[0]
            self.stdout.write(f"   finish: {choice.get('finish_reason')}")

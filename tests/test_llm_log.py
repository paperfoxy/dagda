from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils import timezone

from agent.llm import AssistantMessage, LLMUnavailable, ScriptedLLM, call
from journal import queue
from journal.models import LLMCallLog
from tests.test_runner import BENCH, drain, plan, task

pytestmark = pytest.mark.django_db


def test_every_llm_call_is_logged(enqueue):
    entry = enqueue("bench 3x8 at 60")
    client = ScriptedLLM(
        [
            plan(task(1, "Log bench 3x8 at 60")),
            AssistantMessage(tool_calls=[call("log_workout", **BENCH)]),
            "Logged bench.",
        ]
    )
    drain(client)
    logs = list(LLMCallLog.objects.filter(job__entry=entry))
    assert [log.kind for log in logs] == ["structured", "chat", "chat"]
    assert "bench 3x8 at 60" in logs[0].request["messages"][1]["content"]
    assert logs[0].request["schema"]
    assert logs[1].tool_calls[0]["function"]["name"] == "log_workout"
    assert logs[1].request["tools"]
    assert logs[2].content == "Logged bench."


def test_raw_response_and_usage_are_kept(enqueue):
    class RawClient(ScriptedLLM):
        def chat(self, messages, tools, *, thinking):
            self.last_response = {
                "choices": [{"message": {"content": "x", "reasoning_content": "hmm"}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 7},
            }
            return super().chat(messages, tools, thinking=thinking)

    enqueue("ran")
    drain(RawClient([plan(task(1, "log a run")), "Nothing to do."]))
    log = LLMCallLog.objects.get(job__kind="task")
    assert (log.reasoning, log.prompt_tokens, log.completion_tokens) == ("hmm", 120, 7)
    assert log.response["usage"]["prompt_tokens"] == 120


def test_failed_calls_are_logged(enqueue):
    enqueue("x")
    drain(ScriptedLLM([LLMUnavailable("brigit is down")]))
    log = LLMCallLog.objects.get()
    assert "brigit is down" in log.error


@override_settings(LLM_LOG_CALLS=False)
def test_logging_can_be_switched_off(enqueue):
    enqueue("x")
    drain(ScriptedLLM([plan(), plan()]))
    assert not LLMCallLog.objects.exists()


def test_old_logs_are_pruned(enqueue):
    enqueue("x")
    drain(ScriptedLLM([plan(), plan()]))  # an empty list is checked once
    later = timezone.now() + timedelta(days=31)
    assert queue.prune_llm_logs(later) == 2
    assert not LLMCallLog.objects.exists()


def test_admin_pages(admin_client, enqueue):
    enqueue("bench")
    drain(ScriptedLLM([plan(), plan()]))
    log = LLMCallLog.objects.first()
    assert admin_client.get("/admin/journal/llmcalllog/").status_code == 200
    page = admin_client.get(f"/admin/journal/llmcalllog/{log.pk}/change/").content.decode()
    assert "Messages sent" in page and "bench" in page
    assert admin_client.get(f"/admin/journal/job/{log.job_id}/change/").status_code == 200

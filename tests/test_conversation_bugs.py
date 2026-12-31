"""Faults found going through the whole running conversation before it was merged (27 Dec)."""

import pytest
from django.core.cache import cache

from agent import conversation, prompts
from agent.llm import AssistantMessage, LLMUnavailable, ScriptedLLM
from journal import queue
from journal.models import Clarification, Conversation, Entry, Job, Memory
from tests.test_conversation import GLASS, _on, fill, last, later, say, water  # noqa: F401
from tests.test_runner import call, drain
from tests.test_whole import meal, use
from trackers.meals.models import MealItem

pytestmark = pytest.mark.django_db


def paired(messages):
    """Every tool call has its result straight after it, in order."""
    for n, message in enumerate(messages):
        for offset, made in enumerate(message.get("tool_calls") or [], 1):
            after = messages[n + offset] if n + offset < len(messages) else {}
            assert after.get("tool_call_id") == made["id"], (n, made)


def several(*calls):
    return AssistantMessage(tool_calls=[call(tool, **args) for tool, args in calls])


ASK = ("ask_user", {"question": "How much soup?", "tracker": "meals"})
DRINK = ("log_drink", GLASS)


@pytest.mark.parametrize("calls", [(DRINK, ASK), (DRINK, ASK, DRINK), (ASK, DRINK)])
def test_a_question_among_other_calls_keeps_every_call_with_its_result(enqueue, calls):
    entry, _ = say(enqueue, "glass of water and soup", several(*calls), several(*calls))
    assert entry.status == "needs_input", entry.jobs.last().error
    paired(Conversation.objects.get().messages)


def test_a_change_by_hand_is_told_with_an_answer_too(enqueue):
    first, _ = water(enqueue)
    say(enqueue, "soup", use(ASK[0], **ASK[1]), use(ASK[0], **ASK[1]))
    queue.undo(first)
    queue.answer(Clarification.objects.get(), "300 g")
    client = ScriptedLLM([meal(), "Logged soup.", "OK"])
    drain(client)
    assert f"#{first.pk} has nothing" in last(client, 0)
    _, client = water(enqueue)
    assert "by hand" not in last(client, 0)


def test_a_change_by_hand_while_brigit_works_is_told_next_time(enqueue, monkeypatch):
    first, _ = water(enqueue)
    chat = ScriptedLLM.chat

    def undo_then(self, *args, **kwargs):
        if Entry.objects.get(pk=first.pk).undone_at is None:
            queue.undo(first)
        return chat(self, *args, **kwargs)

    monkeypatch.setattr(ScriptedLLM, "chat", undo_then)
    water(enqueue)
    monkeypatch.undo()
    _, client = water(enqueue)
    assert f"#{first.pk} has nothing" in last(client, 0)


def test_a_question_from_before_condensing_that_was_skipped_is_mentioned(enqueue):
    say(enqueue, "soup", use(ASK[0], **ASK[1]), use(ASK[0], **ASK[1]))
    conversation.start()
    queue.dismiss(Clarification.objects.get())
    _, client = water(enqueue)
    assert "They skipped these" in last(client, 0)


def test_it_does_not_condense_over_and_over_when_brigit_cannot(enqueue):
    water(enqueue)
    fill()
    assert not conversation.idle(ScriptedLLM(["Sure!", "Of course!"]), later(30))
    cache.delete(conversation.RETRY_KEY)  # ten minutes on
    client = ScriptedLLM(["SUMMARY: Water.", "Ready."])
    conversation.idle(client, later(30))
    assert not any("SUMMARY:" in c["messages"][-1]["content"] for c in client.calls)


def test_an_edit_made_while_condensing_is_not_lost(enqueue, monkeypatch):
    water(enqueue)
    chat = ScriptedLLM.chat

    def edit_then(self, *args, **kwargs):
        if not Memory.objects.exists():
            Memory.objects.create(text="They like soup.", source="you")
        return chat(self, *args, **kwargs)

    monkeypatch.setattr(ScriptedLLM, "chat", edit_then)
    client = ScriptedLLM(["SUMMARY: Water.", "SUMMARY: Soup and water."])
    conversation.condense(Conversation.objects.get(), client)
    assert "They like soup." in last(client)
    assert Memory.objects.first().text == "Soup and water."


def test_an_answer_still_works_after_it_is_switched_off(enqueue, settings):
    say(enqueue, "soup", use(ASK[0], **ASK[1]), use(ASK[0], **ASK[1]))
    settings.LLM_CONVERSATION = False
    queue.answer(Clarification.objects.get(), "300 g")
    client = ScriptedLLM([use("open_tracker", tracker="meals"), meal(), "Logged soup.", "OK"])
    drain(client)
    assert MealItem.objects.count() == 1
    sent = client.calls[0]["messages"]
    assert [m["role"] for m in sent] == ["system", "user"] and "300 g" in sent[-1]["content"]
    assert Conversation.objects.get().turns == 1


def test_a_retry_after_brigit_went_away_still_has_the_check(enqueue):
    entry = enqueue("300g soup")
    client = ScriptedLLM([meal(), "Logged soup.", LLMUnavailable("away")])
    drain(client)
    Job.objects.update(available_at=None)
    client = ScriptedLLM(["OK"])
    drain(client)
    assert client.calls[0]["messages"][-1]["content"].startswith(prompts.CHECKING)
    assert entry.jobs.last().result == "Logged soup."

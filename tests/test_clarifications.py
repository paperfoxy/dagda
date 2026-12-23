"""Phase 3: a task can ask the person a question, pause, and carry on with the
answer (or finish without it if the question is dismissed)."""

import json

import pytest
from django.urls import reverse

from agent.llm import AssistantMessage, ScriptedLLM, call
from journal import queue
from journal.models import Clarification, Job
from tests.test_runner import drain, plan, task
from trackers.meals.models import Meal

pytestmark = pytest.mark.django_db

PASTA = {
    "food": "Pasta (cooked)",
    "grams": 250,
    "new_food": {"basis": "100g", "kcal": 158, "protein_g": 6, "carbs_g": 31, "fat_g": 1},
}


def _ask(question="How big was the bowl of pasta?", choices=("150 g", "250 g", "350 g")):
    return AssistantMessage(tool_calls=[call("ask_user", question=question, choices=list(choices))])


def _start(enqueue, *replies, text="bowl of pasta for dinner", with_followup=False):
    entry = enqueue(text)
    tasks = [task(1, "Record a bowl of pasta for dinner today", tracker="meals")]
    if with_followup:
        tasks.append(
            task(2, "How many kcal have I had today?", tracker="meals", mode="ask", depends_on=[1])
        )
    client = ScriptedLLM([plan(*tasks), *replies])
    drain(client)
    return entry, client


def test_ask_user_pauses_only_that_task(enqueue):
    entry, _ = _start(enqueue, _ask(), with_followup=True)
    first = entry.jobs.get(kind="task", plan_ref=1)
    second = entry.jobs.get(kind="task", plan_ref=2)
    assert first.status == Job.Status.NEEDS_INPUT
    assert second.status == Job.Status.BLOCKED
    assert entry.status == "needs_input"
    question = Clarification.objects.get()
    assert question.question == "How big was the bowl of pasta?"
    assert question.choices == ["150 g", "250 g", "350 g", "Use your best estimate"]
    assert not Meal.objects.exists()


def test_answer_resumes_the_same_conversation(enqueue):
    entry, _ = _start(enqueue, _ask(), with_followup=True)
    queue.answer(Clarification.objects.get(), "250 g")
    job = entry.jobs.get(kind="task", plan_ref=1)
    assert job.status == Job.Status.QUEUED
    client = ScriptedLLM(
        [
            AssistantMessage(tool_calls=[call("log_meal", meal="dinner", items=[PASTA])]),
            "Logged 250 g of pasta for dinner.",
            "About 400 kcal so far today.",
        ]
    )
    assert drain(client) == 2
    job.refresh_from_db()
    assert job.status == Job.Status.DONE
    assert entry.jobs.get(plan_ref=2).status == Job.Status.DONE
    assert entry.status == "done"
    assert Meal.objects.get().items.get().grams == 250
    sent = client.calls[0]["messages"]
    answer = sent[-1]
    assert answer["role"] == "tool"
    assert json.loads(answer["content"])["message"] == "The person answered: 250 g"
    assert sent[-2]["tool_calls"][0]["function"]["name"] == "ask_user"


def test_dismiss_finishes_with_what_was_recorded(enqueue):
    entry, _ = _start(
        enqueue,
        AssistantMessage(
            tool_calls=[
                call("log_meal", meal="dinner", items=[PASTA]),
                call("ask_user", question="Was there sauce on it?"),
            ]
        ),
        with_followup=True,
        text="250g pasta for dinner",
    )
    job = entry.jobs.get(kind="task", plan_ref=1)
    assert job.status == Job.Status.NEEDS_INPUT and Meal.objects.exists()
    queue.dismiss(Clarification.objects.get())
    job.refresh_from_db()
    assert job.status == Job.Status.DONE
    assert job.result.startswith("Question dismissed. Logged")
    assert entry.jobs.get(plan_ref=2).status == Job.Status.QUEUED
    with pytest.raises(ValueError, match="already"):
        queue.answer(Clarification.objects.get(), "yes")


def test_question_limits(enqueue):
    two_at_once = AssistantMessage(
        tool_calls=[call("ask_user", question="First?"), call("ask_user", question="Second?")]
    )
    entry, _ = _start(enqueue, two_at_once)
    job = entry.jobs.get(kind="task")
    assert Clarification.objects.count() == 1
    # The second question is dropped unrun, so the answer is the reply's last result.
    assert [c["function"]["name"] for c in job.messages[-1]["tool_calls"]] == ["ask_user"]
    assert not job.tool_calls.filter(ok=False).exists()
    queue.answer(Clarification.objects.get(), "yes")
    drain(ScriptedLLM([_ask("Another?")]))
    queue.answer(Clarification.objects.get(status="open"), "no")
    drain(ScriptedLLM([_ask("A third?")]))
    queue.answer(Clarification.objects.get(status="open"), "maybe")
    drain(ScriptedLLM([_ask("A fourth?"), *["I could not work out the portion."] * 2]))
    job.refresh_from_db()
    assert Clarification.objects.count() == 3
    # nothing was saved, so it says so instead of ending as done (Ben, 23 Dec)
    assert job.status == Job.Status.FAILED
    assert "I could not work out the portion." in job.error
    assert "already asked 3 questions" in job.tool_calls.filter(ok=False).last().message


def test_inbox_answer_and_dismiss_pages(enqueue, logged_in):
    entry, _ = _start(enqueue, _ask())
    question = Clarification.objects.get()
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert "Questions for you" not in page  # no dashboard card: they live in the bell's drawer
    drawer = page[page.index('id="qpanel"') : page.index("</dialog>")]
    assert "How big was the bowl of pasta?" in drawer and 'value="250 g"' in drawer
    assert 'data-q-count data-alerts="0">1</span>' in page
    detail = logged_in.get(entry.get_absolute_url()).content.decode()
    assert "How big was the bowl of pasta?" in detail
    response = logged_in.post(
        reverse("answer_question", args=[question.pk]), {"answer": "350 g", "next": "/"}
    )
    assert response.status_code == 302 and response["Location"] == "/"
    question.refresh_from_db()
    assert question.status == "answered" and question.answer == "350 g"
    after = logged_in.get(reverse("dashboard")).content.decode()
    assert "How big was the bowl of pasta?" not in after
    again = logged_in.post(reverse("dismiss_question", args=[question.pk]), follow=True)
    assert "already answered" in again.content.decode()


def test_typed_answer_and_empty_answer(enqueue, logged_in):
    _start(enqueue, _ask(choices=()))
    question = Clarification.objects.get()
    empty = logged_in.post(
        reverse("answer_question", args=[question.pk]), {"text": "  "}, follow=True
    )
    assert "The answer is empty." in empty.content.decode()
    logged_in.post(reverse("answer_question", args=[question.pk]), {"text": "a big one"})
    question.refresh_from_db()
    assert question.answer == "a big one"


def test_question_pages_need_login(client):
    for name in ("answer_question", "dismiss_question"):
        response = client.post(reverse(name, args=[1]))
        assert response.status_code == 302 and "/login" in response["Location"]


def test_task_prompt_offers_ask_user(enqueue):
    _, client = _start(enqueue, _ask())
    task_call = client.calls[1]
    assert "ask_user" in [t["function"]["name"] for t in task_call["tools"]]
    assert "call ask_user" in task_call["messages"][0]["content"]


def test_calls_after_a_question_are_dropped(enqueue):
    """Qwen's template pairs results with calls by order, so nothing may come after
    the question's answer: a call after ask_user is cut from the reply, unrun."""
    reply = AssistantMessage(
        tool_calls=[
            call("ask_user", question="How much pasta?"),
            call("find_foods", name="pasta"),
        ]
    )
    entry, _ = _start(enqueue, reply)
    job = entry.jobs.get(kind="task")
    assert [c["function"]["name"] for c in job.messages[-1]["tool_calls"]] == ["ask_user"]
    assert not job.tool_calls.exclude(tool="ask_user").exists()
    queue.answer(Clarification.objects.get(), "250 g")
    job.refresh_from_db()
    assert job.messages[-1]["role"] == "tool" and "250 g" in job.messages[-1]["content"]


def test_unclear_entry_question_in_drawer_and_entry_page(enqueue, logged_in):
    """Ben (5 Dec): "bowl o soop" asks what was meant, with brigit's guesses."""
    entry = enqueue("bowl o soop")
    guesses = json.dumps({"tasks": [], "guesses": ["Log a bowl of soup (meals)"]})
    drain(ScriptedLLM([guesses]))
    page = logged_in.get(reverse("dashboard")).content.decode()
    drawer = page[page.index('id="qpanel"') : page.index("</dialog>")]
    assert "What did you mean?" in drawer and 'value="Log a bowl of soup (Meals)"' in drawer
    assert "BRIGIT" in drawer and "Dismiss, log nothing" in drawer
    detail = logged_in.get(entry.get_absolute_url()).content.decode()
    assert "couldn't tell what this meant" in detail and "What did you mean?" in detail
    question = Clarification.objects.get()
    logged_in.post(
        reverse("answer_question", args=[question.pk]), {"answer": "Log a bowl of soup (meals)"}
    )
    drain(ScriptedLLM([plan(task(1, "Record a bowl of soup", tracker="meals")), "Asked."]))
    detail = logged_in.get(entry.get_absolute_url()).content.decode()
    assert "you said “Log a bowl of soup (meals)”" in detail

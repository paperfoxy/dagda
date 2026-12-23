"""brigit checks its own question before it reaches the person (Ben, 23 Dec: "there's no
mechanism for brigit to realise it's asking dumb questions"), but real unknowns are still
asked ("I still want it asking, just not dumb questions")."""

import pytest

from agent import prompts
from agent.llm import AssistantMessage, ScriptedLLM, call
from agent.runner import LOOKED
from journal import queue
from journal.models import Clarification
from tests.test_runner import drain, plan, task
from trackers.meals.models import MealItem

pytestmark = pytest.mark.django_db
PASTA = {"basis": "100g", "kcal": 150, "protein_g": 5, "carbs_g": 30, "fat_g": 1}


@pytest.fixture(autouse=True)
def _on(settings):
    settings.LLM_SECOND_LOOK = True


def ask(question="How much pasta?"):
    return AssistantMessage(tool_calls=[call("ask_user", question=question)])


def log_food(name, grams):
    item = {"food": name, "grams": grams, "new_food": PASTA}
    return AssistantMessage(tool_calls=[call("log_meal", meal="snack", items=[item])])


def run(enqueue, *replies, text="bowl of pasta for lunch", tracker="meals"):
    entry = enqueue(text)
    client = ScriptedLLM([plan(task(1, text, tracker)), *replies])
    drain(client)
    return entry, client


def test_a_silly_question_never_reaches_the_person(enqueue):
    cider = log_food("Cider", 1704)
    entry, client = run(
        enqueue, ask("How big is a pint?"), cider, "Logged.", text="snack, three pints of cider"
    )
    assert entry.status == "done" and not Clarification.objects.exists()
    sent = client.calls[2]["messages"][-1]
    assert sent["role"] == "tool" and "Would a friend who knows this person" in sent["content"]
    assert "Never make up a number" in sent["content"]
    assert MealItem.objects.get().grams == 1704


def test_a_made_up_portion_is_still_refused(enqueue):
    """Dropping the question doesn't let a guess through: how much is a real unknown."""
    entry, _ = run(enqueue, ask(), log_food("Pasta", 250), ask())
    assert not MealItem.objects.exists()
    assert entry.status == "needs_input"


def test_asking_again_sends_it_and_each_question_is_checked(enqueue):
    entry, _ = run(enqueue, ask("What was in it?"), ask("What was in it?"))
    assert entry.status == "needs_input"
    queue.answer(Clarification.objects.get(), "just pasta")
    drain(ScriptedLLM([ask("How big was it?"), ask("How big was it?")]))
    assert entry.status == "needs_input" and Clarification.objects.count() == 2


def test_calendar_questions_go_straight_out(enqueue):
    entry, _ = run(enqueue, ask("What time?"), text="dentist friday", tracker="calendar")
    assert entry.status == "needs_input"


def test_it_can_be_switched_off(enqueue, settings):
    settings.LLM_SECOND_LOOK = False
    entry, _ = run(enqueue, ask())
    assert entry.status == "needs_input"


def test_the_marker_matches_the_prompt():
    assert prompts.SECOND_LOOK.startswith(LOOKED)

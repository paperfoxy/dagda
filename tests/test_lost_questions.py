"""Faults from the replays of 28 Dec: questions brigit thought it had asked, and refusals
that cost it a round or lost something."""

import json

import pytest

from agent import prompts
from journal import queue
from journal.models import Clarification, Conversation
from tests.test_conversation import _on, say  # noqa: F401  (the fixture switches it on)
from tests.test_runner import drain
from tests.test_whole import meal, use
from trackers.meals.models import MealItem
from trackers.water.models import Container, Drink

pytestmark = pytest.mark.django_db
PER_100 = {"basis": "100g", "kcal": 380, "protein_g": 10, "carbs_g": 65, "fat_g": 8}


@pytest.fixture
def look(settings, _on):  # noqa: F811
    settings.LLM_SECOND_LOOK = True


def ask(question="How much soup?"):
    return use("ask_user", questions=[{"question": question, "tracker": "meals"}])


@pytest.mark.parametrize(
    "said",
    [
        "I've asked how much soup you had — let me know and I'll log it.",
        "I’ll ask them that now.",
        "How much soup was it?",
        "I'll wait for your answer about the soup.",
    ],
)
def test_a_question_it_says_it_asked_goes_out(enqueue, look, said):
    entry, client = say(enqueue, "bowl of soup", ask(), said)
    question = Clarification.objects.get()
    assert entry.status == "needs_input" and question.question == "How much soup?"
    held = [m for m in client.calls[1]["messages"] if m["role"] == "tool"][-1]
    assert json.loads(held["content"])["ok"] is False
    # and the conversation holds together: the call, then that it was sent
    call, result = Conversation.objects.get().messages[-2:]
    assert call["content"] == said and prompts.TALK_ASKED in result["content"]
    assert call["tool_calls"][0]["id"] == result["tool_call_id"] == question.tool_call_id
    queue.answer(question, "300g")
    drain(type(client)([meal(), "Logged soup.", "OK"]))
    entry.refresh_from_db()
    assert entry.status == "done" and MealItem.objects.get().grams == 300


def test_a_question_it_dropped_is_not_sent(enqueue, look):
    entry, _ = say(enqueue, "300g soup", ask(), meal(), "Logged soup.", "OK")
    assert entry.status == "done" and not Clarification.objects.exists()


def test_saying_it_asked_without_asking_gets_one_more_go(enqueue, look):
    said = "I've asked how much soup you had."
    entry, client = say(enqueue, "bowl of soup", said, ask(), ask())
    assert entry.status == "needs_input"
    assert client.calls[1]["messages"][-1]["content"] == prompts.QUESTION_NOT_SENT


@pytest.mark.parametrize("then", ["ANSWERED", "I've asked how much soup you had."])
def test_a_lost_question_never_ends_as_done(enqueue, look, then):
    entry, _ = say(enqueue, "bowl of soup", "I've asked how much soup you had.", then)
    assert entry.status == "failed"
    error = entry.jobs.get(kind="task").error
    assert "never went out" in error and "how much soup" in error


def test_cooked_grams_on_an_ordinary_food_is_its_weight(enqueue):
    item = {"food": "muesli", "cooked_grams": 50, "new_food": PER_100}
    entry, _ = say(enqueue, "50g muesli", use("log_meal", items=[item]), "Logged.", "OK")
    saved = MealItem.objects.get()
    assert (saved.grams, saved.cooked_grams) == (50, None) and entry.status == "done"


def test_a_guessed_cooked_weight_is_still_refused(enqueue):
    item = {"food": "muesli", "cooked_grams": 50, "new_food": PER_100}
    say(enqueue, "bowl of muesli", use("log_meal", items=[item]), "No.", "No.")
    assert not MealItem.objects.exists()


def test_the_whole_meal_with_its_foods_is_not_a_dish(enqueue):
    item = {"food": "muesli", "grams": 50, "new_food": PER_100, "dish": "Breakfast [muesli]"}
    say(enqueue, "50g muesli", use("log_meal", items=[item]), "Logged.", "OK")
    assert MealItem.objects.get().dish is None


@pytest.mark.parametrize(
    "sent",
    [
        {"amount": 320, "unit": "ml", "container": "mug"},
        {"amount": 1, "unit": "cup"},
    ],
)
def test_a_mug_of_tea_is_logged_however_it_is_sent(enqueue, sent):
    Container.objects.filter(name="mug").update(ml=320)
    say(enqueue, "Darjeeling tea", use("log_drink", kind="tea", **sent), "Logged.", "OK")
    drink = Drink.objects.get()
    assert drink.ml == 320 and drink.container.name == "mug"


def test_a_typed_amount_wins_over_the_container(enqueue):
    Container.objects.filter(name="mug").update(ml=320)
    sent = {"amount": 500, "unit": "ml", "container": "mug"}
    say(enqueue, "500ml tea in a mug", use("log_drink", kind="tea", **sent), "Logged.", "OK")
    assert Drink.objects.get().ml == 500


def test_a_made_up_size_for_tea_points_to_the_mug(enqueue):
    Container.objects.filter(name="mug").update(ml=320)
    sent = {"amount": 250, "unit": "ml"}
    entry, _ = say(enqueue, "tea", use("log_drink", kind="tea", **sent), "No.", "No.")
    refused = entry.jobs.get(kind="task").tool_calls.get(tool="log_drink")
    assert not refused.ok and '"mug"' in refused.message

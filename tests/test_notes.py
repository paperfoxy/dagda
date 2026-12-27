"""brigit learns from answers (Ben, 7 Dec): what a phrase means is kept as a note, and
a later entry with that phrase gets the note instead of the same question."""

import json

import pytest
from django.urls import reverse

from agent import notes as notebook
from agent.llm import AssistantMessage, ScriptedLLM, call
from journal import queue
from journal.models import Alert, Clarification, Job, Note
from tests.test_runner import drain, plan, task
from trackers.meals.models import Meal
from trackers.water.models import Container

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("phrase", "text", "found"),
    [
        ("napped", "napped 2030 to 2330 yesterday", True),
        ("napped", "Naped 1400-1500", True),  # a typo in a longer word
        ("finished water bottle", "finished my water bottle", True),  # filler words
        ("finished water bottle", "finished 2 water bottles", False),
        ("the bike", "30 min on the bike", True),
        ("the bike", "30 min on the hike", False),  # short words must match exactly
        ("the bike", "bike ride with Sam", False),
        ("my usual bowl", "My usual bowl of pasta", True),
    ],
)
def test_phrase_matching(phrase, text, found):
    assert notebook.phrase_in(phrase, text) is found


def _napped(enqueue):
    """Ben's example: "napped" wasn't understood, so brigit asked."""
    entry = enqueue("napped 2030 to 2330 yesterday")
    drain(ScriptedLLM([json.dumps({"tasks": [], "guesses": ["Log a nap (sleep)"]})]))
    queue.answer(Clarification.objects.get(), "Log sleep from 20:30 to 23:30 on 6 December (Sleep)")
    return entry


def test_what_did_you_mean_answer_teaches_a_note(enqueue):
    entry = _napped(enqueue)
    learned = {
        "tasks": [task(1, "Log sleep from 20:30 to 23:30 yesterday", tracker="sleep")],
        "learned": [
            {"phrase": "napped", "meaning": "a nap: log it as sleep", "tracker": "Sleep"},
            {"phrase": "2030", "meaning": "a time", "tracker": "sleep"},  # dropped: a time
            {"phrase": "kipped", "meaning": "slept", "tracker": "sleep"},  # not in the entry
        ],
    }
    client = ScriptedLLM([json.dumps(learned), "Logged."])
    drain(client)
    assert "learned" in client.calls[0]["messages"][-1]["content"]
    note = Note.objects.get()
    assert (note.phrase, note.meaning, note.tracker) == (
        "napped",
        "a nap: log it as sleep",
        "sleep",
    )
    assert note.learned_from == entry and "Sleep" in note.answer
    alert = Alert.objects.get(kind=notebook.ALERT_KIND)
    assert "napped" in alert.text and alert.note_id == note.pk


def test_next_entry_gets_the_note_and_no_question(enqueue):
    Note.objects.create(phrase="napped", meaning="a nap: log it as sleep", tracker="sleep")
    entry = enqueue("napped 1400 to 1530")
    client = ScriptedLLM(
        [plan(task(1, "Log sleep from 14:00 to 15:30 today", tracker="sleep")), "Logged."]
    )
    drain(client)
    analyse = client.calls[0]["messages"][1]["content"]
    assert "Known meanings" in analyse and '"napped": a nap: log it as sleep (sleep)' in analyse
    assert "learned" not in analyse  # only asked for after an explanation
    assert '"napped"' in client.calls[1]["messages"][1]["content"]
    assert list(entry.notes_used.all()) == list(Note.objects.all())
    # Notes for other trackers stay out of a task's prompt.
    Note.objects.create(
        phrase="the bike", meaning="the stationary bike at the gym", tracker="exercise"
    )
    enqueue("napped on the bike")
    client = ScriptedLLM([plan(task(1, "Log a nap", tracker="sleep")), "Done."])
    drain(client)
    assert "stationary bike" in client.calls[0]["messages"][1]["content"]
    assert "stationary bike" not in client.calls[1]["messages"][1]["content"]


PASTA = {
    "food": "Pasta (cooked)",
    "grams": 350,
    "new_food": {"basis": "100g", "kcal": 158, "protein_g": 6, "carbs_g": 31, "fat_g": 1},
}


def _asked(enqueue, text="my usual bowl of pasta for dinner"):
    entry = enqueue(text)
    ask = AssistantMessage(tool_calls=[call("ask_user", question="How much pasta?")])
    client = ScriptedLLM([plan(task(1, f"Record {text}", tracker="meals")), ask])
    drain(client)
    entry.first_tools = client.calls[1]["tools"]
    return entry


def test_remember_tool_after_an_answer(enqueue):
    entry = _asked(enqueue)
    queue.answer(Clarification.objects.get(), "my usual bowl is 350 g")
    job = entry.jobs.get(kind="task")
    assert json.loads(job.messages[-1]["content"])["note"] == notebook_hint()
    client = ScriptedLLM(
        [
            AssistantMessage(
                tool_calls=[
                    call("log_meal", meal="dinner", items=[PASTA]),
                    call("remember", phrase="my usual bowl", meaning="about 350 g of pasta"),
                ]
            ),
            "Logged 350 g of pasta.",
        ]
    )
    drain(client)
    assert "remember" in [t["function"]["name"] for t in client.calls[0]["tools"]]
    # the same tools as before the question, or brigit has to read the whole prompt again
    assert client.calls[0]["tools"] == entry.first_tools
    job.refresh_from_db()
    assert job.status == Job.Status.DONE and job.result == "Logged 350 g of pasta."
    note = Note.objects.get()
    assert (note.phrase, note.meaning, note.tracker) == (
        "my usual bowl",
        "about 350 g of pasta",
        "meals",
    )
    assert note.question == "How much pasta?"


def notebook_hint():
    from agent.prompts import REMEMBER_HINT

    return REMEMBER_HINT


def test_remember_refuses_made_up_numbers_and_gym_amounts(enqueue):
    entry = _asked(enqueue)
    queue.answer(Clarification.objects.get(), "a big one")
    client = ScriptedLLM(
        [
            AssistantMessage(tool_calls=[call("remember", phrase="usual bowl", meaning="400 g")]),
            AssistantMessage(tool_calls=[call("remember", phrase="lasagne", meaning="a dish")]),
            "Nothing saved.",
        ]
    )
    drain(client)
    messages = list(entry.jobs.get(kind="task").tool_calls.filter(tool="remember"))
    assert not messages[0].ok and "not a number the person gave" in messages[0].message
    assert not messages[1].ok and "words from the person's message" in messages[1].message
    assert not Note.objects.exists()
    assert notebook.problem("the bench", "3x8 at 60", "exercise", "the bench 3x8 at 60")
    assert not notebook.problem("the bike", "the stationary bike", "exercise", "on the bike")


def test_a_note_counts_as_the_amount_given(enqueue):
    """The meals grams guard takes a note's number as the person's own."""
    Note.objects.create(phrase="my usual bowl", meaning="350 g of pasta", tracker="meals")
    entry = enqueue("my usual bowl of pasta for dinner")
    client = ScriptedLLM(
        [
            plan(task(1, "Record my usual bowl of pasta for dinner", tracker="meals")),
            AssistantMessage(tool_calls=[call("log_meal", meal="dinner", items=[PASTA])]),
            "Logged.",
        ]
    )
    drain(client)
    assert Meal.objects.get().items.get().grams == 350
    assert entry.jobs.get(kind="task").tool_calls.get().ok


def test_water_learns_a_container_size():
    tracker = __import__("agent.registry", fromlist=["registry"]).registry.get("water")
    assert tracker.learn("my water bottle", "750 ml") == "Saved the bottle's size: 750 ml."
    assert Container.objects.get(name="bottle").ml == 750
    assert tracker.learn("my water bottle", "1 l") is None  # measured now: a note instead


def test_notes_page_add_edit_forget(logged_in):
    page = logged_in.get(reverse("notes"))
    assert page.status_code == 200 and "Nothing yet" in page.content.decode()
    logged_in.post(
        reverse("notes"),
        {"phrase": "the bike", "meaning": "stationary bike", "tracker": "exercise"},
    )
    note = Note.objects.get()
    assert note.source == "you"
    dupe = logged_in.post(
        reverse("notes"), {"phrase": "The  Bike", "meaning": "x", "tracker": "exercise"}
    )
    assert "already a note" in dupe.content.decode()
    listed = logged_in.get(reverse("notes")).content.decode()
    assert "“the bike”" in listed and "stationary bike" in listed and "Gym" in listed
    logged_in.post(
        reverse("note_edit", args=[note.pk]),
        {"phrase": "the bike", "meaning": "the stationary bike at the gym", "tracker": "exercise"},
    )
    note.refresh_from_db()
    assert note.meaning == "the stationary bike at the gym"
    assert logged_in.get(reverse("note_edit", args=[note.pk])).status_code == 200
    assert (
        "What brigit knows"
        in logged_in.get(reverse("settings_section", args=["brigit"])).content.decode()
    )
    logged_in.post(reverse("note_forget", args=[note.pk]))
    assert not Note.objects.exists()


def test_learned_alert_has_a_forget_key(logged_in):
    note = notebook.save(
        phrase="the bike", meaning="the stationary bike at the gym", tracker="exercise"
    )
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert reverse("note_forget", args=[note.pk]) in page and "brigit learned" in page
    logged_in.post(reverse("note_forget", args=[note.pk]), {"next": "/"})
    assert not Alert.objects.filter(kind=notebook.ALERT_KIND).exists()


def test_entry_page_lists_notes_used(enqueue, logged_in):
    note = Note.objects.create(phrase="the bike", meaning="the stationary bike", tracker="exercise")
    entry = enqueue("30 min on the bike")
    entry.notes_used.add(note)
    page = logged_in.get(entry.get_absolute_url()).content.decode()
    assert "brigit remembered" in page and "the stationary bike" in page

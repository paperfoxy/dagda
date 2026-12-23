"""Running old entries through brigit again (journal.replay)."""

import pytest
from django.core.management import CommandError, call_command

from agent.llm import ScriptedLLM
from journal import queue, replay
from journal.management.commands.replay import _code_version, _entries_in
from journal.models import Clarification, Entry, LLMCallLog
from tests.test_runner import drain
from tests.test_whole import FOOD, meal, route, use
from trackers.meals.models import Food, MealItem

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _on(settings):
    settings.LLM_WHOLE_MESSAGE = True


def log(enqueue, text, food):
    entry = enqueue(text)
    drain(ScriptedLLM([route("meals"), meal(food), "Logged.", "Logged."]))
    return entry


def test_an_entry_is_read_again_as_things_stood_when_it_was_typed(enqueue):
    before = log(enqueue, "300g rice", "Rice")
    entry = log(enqueue, "300g soup", "Soup")
    after = log(enqueue, "300g chips", "Chips")
    waiting = enqueue("glass of water")
    old = replay.outcome(entry)
    assert "300 g Soup" in old.saved[0]

    client = ScriptedLLM([route("meals"), meal("Broth"), "Logged.", "Logged broth."])
    new = replay.run(Entry.objects.get(pk=entry.pk), client)
    assert "300 g Broth" in new.saved[0] and new.status == "done"
    assert set(Food.objects.values_list("name", flat=True)) == {"Rice", "Broth"}
    assert not Entry.objects.filter(pk__in=[after.pk, waiting.pk]).exists()
    assert MealItem.objects.filter(source_entry=before).exists()


def test_questions_get_the_answers_given_the_first_time(enqueue):
    ask = use("ask_user", question="How much?", tracker="meals")
    entry = enqueue("soup")
    drain(ScriptedLLM([route("meals"), ask]))
    queue.answer(Clarification.objects.get(), "300 g")
    drain(ScriptedLLM([meal(), "Logged."]))

    again = ScriptedLLM([route("meals"), ask, meal(), "Logged."])
    new = replay.run(Entry.objects.get(pk=entry.pk), again)
    assert new.questions == [("How much?", "300 g")] and new.saved
    text = replay.entry_lines(entry, [("One brigit", new)])
    assert "Asked: How much?" in text and "Answered: 300 g" in text
    assert "1 questions, 0 entries saved nothing" in replay.totals([[("One brigit", new)]])


def test_each_call_says_where_its_time_went():
    log = LLMCallLog(
        duration_ms=52_400,
        tool_calls=[{"function": {"name": "log_meal"}}],
        response={
            "timings": {
                "cache_n": 6900, "prompt_n": 812, "prompt_ms": 41_000,
                "predicted_n": 60, "predicted_ms": 11_000,
            }
        },
    )  # fmt: skip
    assert replay.call_line(log) == (
        "log_meal: 52 s, read 812 new tokens in 41 s, remembered 6900, wrote 60 in 11 s"
    )
    # a server that only counts tokens
    log = LLMCallLog(duration_ms=9000, prompt_tokens=700, completion_tokens=12)
    assert replay.call_line(log) == "reply: 9 s, read 700 new tokens, wrote 12"


def test_the_test_set_is_39_entries():
    assert len(set(replay.TEST_SET)) == 39 and FOOD


def test_entries_can_be_read_from_another_servers_file(enqueue, tmp_path):
    entry = log(enqueue, "300g rice", "Rice")
    file = tmp_path / "entries.json"
    call_command("dumpdata", "journal", output=str(file), verbosity=0)
    assert _entries_in(file) == {entry.pk}
    file.write_text("not json")
    with pytest.raises(CommandError):
        _entries_in(file)


def test_the_file_says_which_code_ran():
    assert _code_version().startswith("Dagda 0.")

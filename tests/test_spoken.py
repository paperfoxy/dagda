"""Numbers in words count like digits, nothing ends unsaved in silence, and a meal can't
be eaten in the future (Ben, 23 Dec)."""

from datetime import datetime

import pytest
from django.utils import timezone

from agent import notes, spoken
from agent.amounts import gave_numbers, typed_numbers
from agent.contract import ToolContext
from agent.llm import AssistantMessage, ScriptedLLM, call
from journal.models import Alert, Clarification, Entry, Job
from tests.test_runner import drain, plan, task
from trackers.calendar.tracker import _time_typed
from trackers.exercise.tracker import LogWorkoutArgs, _log_workout
from trackers.meals.models import Meal
from trackers.meals.tracker import LogMealArgs, _log_meal
from trackers.sleep.tracker import LogNightArgs, _log_night

pytestmark = pytest.mark.django_db
TOAST = {"basis": "serving", "kcal": 90, "protein_g": 3, "carbs_g": 15, "fat_g": 1}


def ctx(text, hour=12, minute=0):
    at = timezone.make_aware(datetime(2026, 12, 23, hour, minute))
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=at)
    entry.refresh_from_db()
    return ToolContext(now=at, entry=entry)


@pytest.mark.parametrize(
    ("text", "out"),
    [
        ("snack, three pints of cider", "snack, 3 pints of cider"),
        ("a pint", "1 pint"),
        ("half a pint", "0.5 pint"),
        ("twenty-five minutes", "25 minutes"),
        ("two hundred and fifty grams", "250 grams"),
        ("a couple of hundred grams", "200 grams"),
        ("half a dozen eggs", "6 eggs"),
        ("an hour and a half", "90 minutes"),
        ("half an hour", "30 minutes"),
        ("two and a half hours", "2.5 hours"),
        ("half seven", "7:30"),
        ("quarter past six", "6:15"),
        ("quarter to one", "12:45"),
        ("half 5k", "half 5k"),
        ("had one of those", "had one of those"),
        ("the big one", "the big one"),
        ("someone often weighed in", "someone often weighed in"),
    ],
)
def test_digits(text, out):
    assert spoken.digits(text) == out


@pytest.mark.parametrize(
    ("text", "given"),
    [
        ("snack, three pints of cider", True),
        ("walked for an hour", True),
        ("bench, three sets of ten at sixty", True),
        ("a bowl of pasta", False),
        ("some toast and butter", False),
        ("lunch at half seven", False),  # a time isn't an amount
    ],
)
def test_words_count_as_an_amount(text, given):
    assert gave_numbers(ctx(text)) is given


def test_three_pints_of_cider_logs_without_a_question():
    """Entry 114: three questions about the size of a pint."""
    cider = {"basis": "100g", "kcal": 43, "protein_g": 0, "carbs_g": 4, "fat_g": 0}
    args = LogMealArgs(meal="snack", items=[{"food": "Cider", "grams": 1704, "new_food": cider}])
    result = _log_meal(ctx("snack, three pints of cider"), args)
    assert result.ok, result.message


def test_a_standard_measure_needs_no_note():
    why = notes.problem("pint", "a pint is 568 g", "meals", "three pints of cider", [3.0])
    assert "standard size" in why
    assert "not a number" in notes.problem("bowl", "a bowl is 350 g", "meals", "a bowl", [])


def test_two_answers_are_enough(enqueue):
    c = ctx("pasta for lunch")
    c.job = Job.objects.create(entry=c.entry, kind="task", tracker="meals", mode="change")
    pasta = {"basis": "100g", "kcal": 150, "protein_g": 5, "carbs_g": 30, "fat_g": 1}
    args = LogMealArgs(items=[{"food": "Pasta", "grams": 300, "new_food": pasta}])

    def answer(text):
        Clarification.objects.create(job=c.job, question="?", answer=text, status="answered")

    assert not _log_meal(c, args).ok
    answer("a bowl")
    assert not _log_meal(c, args).ok
    answer("a big one")
    assert _log_meal(c, args).ok


def test_gym_still_refuses_reps_when_only_a_length_was_given():
    sets = [{"name": "Bench Press", "sets": [{"reps": 8, "weight_kg": 60}]}]
    for text in ("an hour at the gym, did bench", "2 hours at the gym, did bench"):
        result = _log_workout(ctx(text), LogWorkoutArgs(exercises=sets))
        assert not result.ok and "ask_user" in result.message
    rower = [{"name": "Rower", "sets": [{"duration_minutes": 30}]}]
    assert _log_workout(ctx("half an hour on the rower"), LogWorkoutArgs(exercises=rower)).ok


@pytest.mark.parametrize(
    ("text", "value", "given"),
    [
        ("dentist at half seven", "19:30", True),
        ("dentist at seven", "19:00", True),
        ("dentist seven thirty", "19:30", False),  # no word says it's a time: asks
        ("dentist at seven thirty", "19:30", True),
        ("drinks at quarter past six", "18:15", True),
        ("meet dan in an hour", "13:00", True),
        ("meet dan in twenty mins", "12:20", True),
        ("meet dan in an hour", "15:00", False),
        ("dinner for two friday", "14:00", False),
        ("meeting for an hour friday", "13:00", False),
        ("pub with a couple of mates friday", "14:00", False),
        ("pub after work friday", "17:30", False),
    ],
)
def test_calendar_reads_times_in_words(text, value, given):
    assert _time_typed(ctx(text), value) is given


@pytest.mark.parametrize(
    ("text", "args", "ok"),
    [
        ("bed at eleven up at seven", {"asleep_time": "23:00", "woke_time": "07:00"}, True),
        ("slept quarter to 11 till 7", {"asleep_time": "22:45", "woke_time": "07:00"}, True),
        ("just woke up, slept eight hours", {"hours": 8, "woke_time": "07:10"}, True),
        ("just woke up, slept eight hours", {"hours": 8, "woke_time": "05:30"}, False),
        ("slept eight hours", {"hours": 8, "woke_time": "07:00"}, False),
    ],
)
def test_sleep_reads_times_in_words(text, args, ok):
    result = _log_night(ctx(text, 7, 12), LogNightArgs(date="today", **args))
    assert result.ok is ok, result.message


def test_a_meal_cannot_be_eaten_later_today():
    item = {"food": "Toast", "servings": 1, "new_food": TOAST}
    result = _log_meal(ctx("toast then dentist at 3"), LogMealArgs(time="15:00", items=[item]))
    assert not result.ok and "still to come" in result.message
    assert not Meal.objects.exists()
    # after midnight, last night's late dinner is not in the future
    late = _log_meal(
        ctx("dinner at 11pm", 1, 10), LogMealArgs(time="23:00", meal="dinner", items=[item])
    )
    assert late.ok, late.message


LOG_TOAST = {"items": [{"food": "Toast", "servings": 1, "new_food": TOAST}]}


def test_a_question_in_plain_words_gets_a_second_chance(enqueue):
    entry = enqueue("had pasta for lunch")
    ask = AssistantMessage(tool_calls=[call("ask_user", question="How much pasta?")])
    drain(ScriptedLLM([plan(task(1, "Log pasta", "meals")), "How much pasta was it?", ask]))
    assert entry.status == "needs_input"


def test_nothing_saved_is_never_done(enqueue):
    entry = enqueue("20 min on the rower")
    no = "None of my tools can do this."
    client = ScriptedLLM([plan(task(1, "Log rowing", "meals")), no, no])
    drain(client)
    job = entry.jobs.get(kind="task")
    assert job.status == Job.Status.FAILED and no in job.error
    assert Alert.objects.filter(kind="dagda.task_failed").exists()
    assert "Nothing has been saved yet" in client.calls[-1]["messages"][-1]["content"]


def test_lookups_alone_are_not_a_result(enqueue):
    entry = enqueue("had pasta")
    look = AssistantMessage(tool_calls=[call("find_foods", name="pasta")])
    drain(ScriptedLLM([plan(task(1, "Log pasta", "meals")), *[look] * 14]))
    assert entry.jobs.get(kind="task").status == Job.Status.FAILED


def test_the_nudge_can_still_save(enqueue):
    entry = enqueue("had toast")
    save = AssistantMessage(tool_calls=[call("log_meal", **LOG_TOAST)])
    drain(ScriptedLLM([plan(task(1, "Log toast", "meals")), "Logged toast.", save, "Logged."]))
    assert entry.status == "done" and Meal.objects.count() == 1


def test_typed_numbers_reads_words():
    assert typed_numbers(ctx("three sets of ten at sixty")) == [3, 10, 60]

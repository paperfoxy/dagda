import json
import re
from datetime import date, time, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.llm import AssistantMessage, ScriptedLLM, call
from journal import queue
from journal.models import Clarification, Entry, Job, ToolCallLog
from journal.worker import process_one
from trackers.exercise import services as exercise
from trackers.exercise.models import Set, Workout
from trackers.meals import services as meals
from trackers.meals.models import Dish, Meal, MealItem
from trackers.meals.services import FoodValues, ItemData

pytestmark = pytest.mark.django_db

DAY = date(2026, 12, 3)


def _entry(text="x"):
    return Entry.objects.create(text=text)


def _foods():
    for name in ("Oats", "Milk", "Banana"):
        meals.save_food(name, FoodValues(kcal=100, protein_g=1), estimate=False)


def _breakfast(entry, *items):
    return meals.log_meal(
        day=DAY, meal_type="breakfast", at=time(8, 0), items=list(items), source_entry=entry
    )[0]


def _bench(entry, day=DAY, new_session=False, name="Bench"):
    return exercise.log_workout(
        day=day,
        name="Push",
        start_time=time(18, 0),
        exercises=[(name, [exercise.SetData(reps=8, weight_kg=60)] * 3)],
        source_entry=entry,
        new_session=new_session,
    )[0]


# --- records and undo in the trackers ----------------------------------------------


def test_undo_removes_a_meal_the_entry_made():
    _foods()
    entry = _entry()
    _breakfast(entry, ItemData("Oats", grams=50, dish="Porridge"), ItemData("Milk", grams=200))
    (record,) = queue.entry_records(entry)[0][1]
    assert record.label.startswith("Breakfast, Thu 3 Dec: 50 g Oats (Porridge), 200 g Milk")
    assert queue.undo(entry) == 2
    assert not Meal.objects.exists() and not Dish.objects.exists()
    entry.refresh_from_db()
    assert entry.status == "undone"
    assert queue.entry_records(entry) == []


def test_undo_keeps_what_another_entry_added_to_the_same_meal():
    _foods()
    first, second = _entry("oats"), _entry("and a banana")
    meal = _breakfast(first, ItemData("Oats", grams=50, dish="Porridge"))
    _breakfast(second, ItemData("Milk", grams=100, dish="Porridge"), ItemData("Banana", grams=120))
    assert queue.undo(second) == 2
    assert [i.food.name for i in meal.items.all()] == ["Oats"]
    assert Dish.objects.get().name == "Porridge"


def test_recipe_dish_items_belong_to_the_entry():
    _foods()
    meals.save_recipe("Porridge", [ItemData("Oats", grams=50), ItemData("Milk", grams=200)])
    entry = _entry()
    _breakfast(entry, ItemData("Porridge", servings=1))
    assert MealItem.objects.filter(source_entry=entry).count() == 2
    queue.undo(entry)
    assert not Meal.objects.exists()


def test_undo_removes_sets_and_empty_workouts():
    first, second = _entry("bench"), _entry("then squats")
    workout = _bench(first)
    _bench(second, name="Squat")
    assert workout.exercises.count() == 2
    (record,) = queue.entry_records(second)[0][1]
    assert record.label == "Push, Thu 3 Dec: Squat: 3 × 8 reps @ 60 kg"
    queue.undo(second)
    assert [we.exercise.name for we in workout.exercises.all()] == ["Bench"]
    queue.undo(first)
    assert not Workout.objects.exists()


def test_extra_sets_on_the_same_exercise_are_undone_alone():
    first, second = _entry(), _entry()
    workout = _bench(first)
    _bench(second)
    assert Set.objects.count() == 6
    queue.undo(second)
    assert Set.objects.count() == 3 and Workout.objects.filter(pk=workout.pk).exists()


def test_corrected_sets_still_belong_to_the_first_entry():
    first, correction = _entry(), _entry("it was 65")
    workout = _bench(first)
    exercise.replace_sets(
        workout, "Bench", [exercise.SetData(reps=8, weight_kg=65)], source_entry=correction
    )
    assert set(Set.objects.values_list("source_entry", flat=True)) == {first.pk}
    queue.undo(first)
    assert not Workout.objects.exists()


def test_strong_imports_are_not_touched():
    entry = _entry()
    exercise.log_workout(day=DAY, exercises=[("Row", [exercise.SetData(reps=10)])])
    assert queue.undo(entry) == 0
    assert Workout.objects.count() == 1


# --- the queue side ------------------------------------------------------------------


def _waiting_entry():
    entry = queue.enqueue_entry("bench and a question")
    analyse = entry.jobs.get()
    queue.complete(analyse, "Two tasks.")
    asking = Job.objects.create(entry=entry, kind=Job.Kind.TASK, status=Job.Status.NEEDS_INPUT)
    blocked = Job.objects.create(entry=entry, kind=Job.Kind.TASK, status=Job.Status.BLOCKED)
    Clarification.objects.create(job=asking, question="How heavy?", tool_call_id="c1")
    return entry, asking, blocked


def test_undo_stops_unfinished_tasks_and_questions():
    entry, asking, blocked = _waiting_entry()
    queue.undo(entry)
    asking.refresh_from_db()
    blocked.refresh_from_db()
    assert asking.status == blocked.status == Job.Status.SKIPPED
    assert not queue.open_questions().exists()


def test_undo_and_rerun_wait_for_a_running_job():
    entry, asking, _ = _waiting_entry()
    Job.objects.filter(pk=asking.pk).update(status=Job.Status.RUNNING)
    with pytest.raises(ValueError, match="working on this entry"):
        queue.undo(entry)
    with pytest.raises(ValueError, match="working on this entry"):
        queue.rerun(entry)


def test_rerun_starts_again_with_one_analyse_job():
    entry, _, _ = _waiting_entry()
    queue.undo(entry)
    queue.rerun(entry)
    entry.refresh_from_db()
    assert entry.undone_at is None
    (job,) = entry.jobs.all()
    assert job.kind == Job.Kind.ANALYSE and job.status == Job.Status.QUEUED
    assert entry.status == "queued"
    assert not Clarification.objects.exists()


BENCH = {
    "date": "today",
    "name": "Push",
    "exercises": [{"name": "Bench", "sets": [{"reps": 8, "weight_kg": 60}] * 3}],
}


def _run(client):
    while process_one(client, "test"):
        pass


def _bench_script():
    plan = json.dumps(
        {
            "tasks": [
                {
                    "id": 1,
                    "tracker": "exercise",
                    "mode": "change",
                    "instruction": "Log bench",
                    "depends_on": [],
                }
            ]
        }
    )
    return [plan, AssistantMessage(tool_calls=[call("log_workout", **BENCH)]), "Logged."]


def test_rerun_replaces_the_records_and_reads_the_entry_time():
    entry = queue.enqueue_entry("bench 3x8 at 60")
    typed = timezone.now() - timedelta(days=2)
    Entry.objects.filter(pk=entry.pk).update(created_at=typed)
    _run(ScriptedLLM(_bench_script()))
    assert Set.objects.count() == 3
    queue.rerun(entry)
    client = ScriptedLLM(_bench_script())
    _run(client)
    assert Set.objects.count() == 3 and Workout.objects.count() == 1
    assert Workout.objects.get().started_at.date() <= timezone.localtime(typed).date()
    prompt = client.calls[0]["messages"][1]["content"]
    assert timezone.localtime(typed).strftime("%A %d %B %Y, %H:%M") in prompt


# --- pages ---------------------------------------------------------------------------


def test_history_page_lists_entries_with_records(logged_in):
    _foods()
    entry = _entry("porridge")
    _breakfast(entry, ItemData("Oats", grams=50))
    page = logged_in.get(reverse("history")).content.decode()
    assert "porridge" in page and "50 g Oats" in page
    assert reverse("entry_action", args=[entry.pk, "undo"]) in page
    assert reverse("history") in logged_in.get(reverse("dashboard")).content.decode()


def test_undo_flips_to_confirm_then_undoes(logged_in):
    _foods()
    entry = _entry("porridge")
    _breakfast(entry, ItemData("Oats", grams=50))
    url = reverse("entry_action", args=[entry.pk, "undo"])
    # no confirm page: the key flips in place, and says what it removes
    assert logged_in.get(url).url == entry.get_absolute_url()
    for page in (reverse("history"), entry.get_absolute_url()):
        html = logged_in.get(page).content.decode()
        assert (
            "data-confirm" in html and "Removes 1 record. The entry stays, marked undone." in html
        )
    assert Meal.objects.exists()
    response = logged_in.post(url, follow=True)
    assert "Removed 1 record." in response.content.decode()
    assert not Meal.objects.exists()
    assert "undone" in logged_in.get(entry.get_absolute_url()).content.decode()


def test_rerun_page_requeues(logged_in):
    entry = queue.enqueue_entry("x")
    queue.complete(entry.jobs.get(), "Nothing to record.")
    url = reverse("entry_action", args=[entry.pk, "rerun"])
    assert (
        "brigit reads it again from the start."
        in logged_in.get(reverse("history")).content.decode()
    )
    logged_in.post(url)
    assert entry.jobs.get().status == Job.Status.QUEUED


def test_history_filters_and_timeline(logged_in):
    done = queue.enqueue_entry("ran 5k")
    queue.complete(done.jobs.get(), "Nothing to record.")
    stuck = _entry("mystery")
    stuck.undone_at = timezone.now()
    stuck.save()
    page = logged_in.get(reverse("history")).content.decode()
    assert page.count('class="hx-tl ') == 2 and "Last two weeks" in page
    assert 'data-side-toggle aria-controls="hx-side"' in page
    undone = logged_in.get(reverse("history") + "?s=undone").content.decode()
    undone = undone.split('class="btn qe-all"', 1)[1]  # the page, after the bell's drawer
    assert "mystery" in undone and "ran 5k" not in undone


def test_unknown_action_is_404(logged_in):
    entry = _entry()
    assert logged_in.get(reverse("entry_action", args=[entry.pk, "explode"])).status_code == 404


def test_old_records_backfill_from_their_meal_and_workout():
    from importlib import import_module

    from django.apps import apps

    _foods()
    entry = _entry()
    meal = _breakfast(entry, ItemData("Oats", grams=50))
    workout = _bench(entry)
    MealItem.objects.update(source_entry=None)
    Set.objects.update(source_entry=None)
    import_module("trackers.meals.migrations.0006_item_source_entry").from_meals(apps, None)
    import_module("trackers.exercise.migrations.0003_set_source_entry").from_workouts(apps, None)
    assert meal.items.get().source_entry == entry
    assert {s.source_entry_id for s in Set.objects.all()} == {entry.pk}
    assert workout.pk


def test_entry_page_shows_each_tool_call_and_question_as_a_ticket_sub_card(logged_in):
    entry = _entry("had a rice bowl")
    task = Job.objects.create(
        entry=entry,
        kind="task",
        tracker="meals",
        plan_ref=1,
        status="done",
        instruction="Log a rice bowl.",
        result="Logged lunch.",
    )
    ToolCallLog.objects.create(job=task, tool="log_meal", ok=False, message="How much rice?")
    ToolCallLog.objects.create(job=task, tool="ask_user", ok=True, message="Asked a question.")
    ToolCallLog.objects.create(job=task, tool="log_meal", ok=True, message="Logged lunch.")
    Clarification.objects.create(
        job=task,
        question="Your usual?",
        choices=["My usual", "Different"],
        tool_call_id="x",
        status="answered",
        answer="My usual",
    )
    page = logged_in.get(entry.get_absolute_url()).content.decode()
    assert "tool call</summary>" not in page  # Ben: nothing to expand
    assert len(re.findall(r'class="en-sub[ "]', page)) == 4 and page.count("en-sub is-err") == 1
    assert page.index("Asked a question.") < page.index("Your usual?") < page.rindex("log meal")
    assert 'class="et-n">01<' in page and "MEALS" in page and "Change this entry" in page
    assert "en-choice is-picked" in page and "How it went" in page

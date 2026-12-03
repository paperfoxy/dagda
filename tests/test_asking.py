"""When brigit should ask rather than guess: the prompts and an end-to-end run
of "went on a walk" that asks and then logs the answer."""

import pytest

from agent import prompts
from agent.llm import AssistantMessage, ScriptedLLM, call
from journal import queue
from journal.models import Clarification, Job
from tests.test_runner import drain, plan, task
from trackers.exercise.models import Set
from trackers.exercise.tracker import ExerciseTracker
from trackers.meals.tracker import MealsTracker

pytestmark = pytest.mark.django_db


def test_shared_rules_forbid_invented_numbers():
    system = prompts.task_system(name="Exercise", mode="change", guidance="")
    assert "Never invent numbers the person did not give" in system
    assert '"Use your best estimate"' in system
    assert "Choices are only for answers the person has given before" in system
    # Question tasks never save, so they don't get the asking rule.
    ask = prompts.task_system(name="Exercise", mode="ask", guidance="")
    assert "Never invent numbers" not in ask
    assert "Prefer a sensible estimate" not in system
    assert "Never add details the person did not give" in prompts.ANALYSE_SYSTEM


def test_meals_asks_about_vague_portions_of_dense_food():
    guidance = MealsTracker().guidance_for("change")
    assert "pasta" in guidance and '"a bowl"' in guidance
    assert "call ask_user for the portion" in guidance
    assert "log one medium one without asking" in guidance
    assert "known per 100 g with no serving weight, the grams of a medium one" in guidance
    assert "call find_meals with that food and days 90" in guidance
    assert "do not ask its size" in guidance
    assert "do not estimate its nutrition" in guidance and "ready meal" in guidance
    assert "rather than asking" not in guidance


def test_exercise_asks_about_a_walk_with_no_numbers():
    guidance = ExerciseTracker().guidance_for("change")
    assert "If either is missing, call ask_user first" in guidance
    assert "never invent the other" in guidance
    assert "ask for any missing sets, reps or weight" in guidance
    assert "same as last time" in guidance
    assert "call find_workouts with that exercise and days 90" in guidance
    assert "If there are none, give no choices" in guidance


def test_walk_asks_then_logs_the_answer(enqueue):
    entry = enqueue("went on a walk")
    drain(
        ScriptedLLM(
            [
                plan(task(1, "Record a walk today")),
                AssistantMessage(
                    tool_calls=[
                        call(
                            "ask_user",
                            question="How long or how far was the walk?",
                            choices=["About 20 minutes", "About 45 minutes", "About 5 km"],
                        )
                    ]
                ),
            ]
        )
    )
    job = entry.jobs.get(kind="task")
    assert job.status == Job.Status.NEEDS_INPUT and not Set.objects.exists()
    queue.answer(Clarification.objects.get(), "About 45 minutes")
    walk = {"name": "Walk", "sets": [{"duration_minutes": 45}]}
    drain(
        ScriptedLLM(
            [
                AssistantMessage(tool_calls=[call("log_workout", name="Walk", exercises=[walk])]),
                "Logged a 45 minute walk.",
            ]
        )
    )
    job.refresh_from_db()
    assert job.status == Job.Status.DONE
    assert Set.objects.get().duration_s == 45 * 60


def test_meals_uses_raw_nutrition_only_when_saved_and_unchanged_by_cooking():
    guidance = MealsTracker().guidance_for("change")
    assert "If a raw or dry version of that food is already saved" in guidance
    assert "cooking only adds or loses water" in guidance
    assert "cooked_grams set to the cooked weight" in guidance
    assert "fat drained from mince" in guidance
    assert "Never save a new raw food just to log it" in guidance


def test_estimate_is_always_offered_last(enqueue):
    from agent.runner import ESTIMATE

    entry = enqueue("went for a run")
    drain(
        ScriptedLLM(
            [
                plan(task(1, "Record a run today")),
                AssistantMessage(
                    tool_calls=[
                        call(
                            "ask_user",
                            question="How far and how long was the run?",
                            choices=["5 km in 27:00", "use your best estimate", "8 km in 45:00"],
                        )
                    ]
                ),
            ]
        )
    )
    question = Clarification.objects.get(job__entry=entry)
    assert question.choices == ["5 km in 27:00", "8 km in 45:00", ESTIMATE]


def test_new_food_field_allows_estimates_for_plain_food_only():
    from trackers.meals.tracker import ItemArgs

    description = ItemArgs.model_fields["new_food"].description
    assert "fine for plain food, never for pre-made food" in description

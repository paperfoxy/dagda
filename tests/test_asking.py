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
    assert '"Use your best estimate"' in system and "nutrition of pre-made food" in system
    assert "Prefer a sensible estimate" not in system
    assert "Never add details the person did not give" in prompts.ANALYSE_SYSTEM


def test_meals_asks_about_vague_portions_of_dense_food():
    guidance = MealsTracker().guidance_for("change")
    assert "pasta" in guidance and '"a bowl"' in guidance
    assert "call ask_user for the portion" in guidance
    assert "log servings 1 of a medium one without asking" in guidance
    assert "do not ask its size" in guidance
    assert "do not estimate its nutrition" in guidance and "ready meal" in guidance
    assert "rather than asking" not in guidance


def test_exercise_asks_about_a_walk_with_no_numbers():
    guidance = ExerciseTracker().guidance_for("change")
    assert "If either is missing, call ask_user first" in guidance
    assert "never invent the other" in guidance
    assert "ask for any missing sets, reps or weight" in guidance
    assert "same as last time" in guidance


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


def test_meals_logs_raw_weights_as_the_cooked_food():
    guidance = MealsTracker().guidance_for("change")
    assert "log the cooked food at its cooked weight, not the raw food" in guidance
    assert "100 g dry pasta is 250 g cooked pasta" in guidance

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
    assert "Choices come only from the records" in system
    # recipes are Meals' own business (review 5, P5)
    assert "recipe" not in system
    assert "the recipe as written" in MealsTracker().guidance_for("change")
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
    assert "call find_meals with that food and days 90" in guidance
    assert "do not ask its size" in guidance
    assert "do not estimate its nutrition" in guidance and "ready meal" in guidance
    assert "rather than asking" not in guidance


def test_exercise_asks_about_a_walk_with_no_numbers():
    guidance = ExerciseTracker().guidance_for("change")
    assert "If either is missing, call ask_user first" in guidance
    assert "leave the other blank" in guidance
    assert "ask for any missing sets, reps or weight" in guidance
    assert "same as last time" in guidance
    assert "call find_workouts with that exercise and days 90" in guidance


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


def test_gym_questions_end_with_leave_it_blank(enqueue):
    """Ben (5 Dec): Gym never guesses, so its last button is "Leave it blank"."""
    from agent.prompts import LEAVE_BLANK

    entry = enqueue("treadmill run")
    drain(
        ScriptedLLM(
            [
                plan(task(1, "Record a treadmill run today")),
                AssistantMessage(
                    tool_calls=[
                        call(
                            "ask_user",
                            question="How far and how long was the treadmill run?",
                            choices=["5 km in 27:00", "use your best estimate", "8 km in 45:00"],
                        )
                    ]
                ),
            ]
        )
    )
    question = Clarification.objects.get(job__entry=entry)
    assert question.choices == ["5 km in 27:00", "8 km in 45:00", LEAVE_BLANK]


def test_new_food_field_allows_estimates_for_plain_food_only():
    from trackers.meals.tracker import ItemArgs

    description = ItemArgs.model_fields["new_food"].description
    assert "for branded food only if the person chose the estimate" in description
    assert "local takeaway" in description  # nobody has a label for those (Ben's log)


def test_meals_asks_what_was_in_a_mixed_dish():
    guidance = MealsTracker().guidance_for("change")
    assert '"rice bowl"' in guidance
    assert "never save it as a new food with guessed nutrition" in guidance
    assert "Call ask_user for what was in it" in guidance
    assert "log each ingredient as its own item" in guidance
    assert "with dish set to the dish name" in guidance


def _log(text, answered=None, basis="100g", **item):
    from django.utils import timezone

    from agent.contract import ToolContext
    from journal.models import Entry
    from trackers.meals.tracker import LogMealArgs, _log_meal

    entry = Entry.objects.create(text=text)
    job = Job.objects.create(entry=entry, kind="task", tracker="meals", mode="change")
    if answered:
        Clarification.objects.create(
            job=job, question="How big?", tool_call_id="c1", status="answered", answer=answered
        )
    ctx = ToolContext(now=timezone.now(), entry=entry, job=job)
    values = {"basis": basis, "kcal": 150, "protein_g": 5, "carbs_g": 25, "fat_g": 3}
    args = LogMealArgs(meal="dinner", items=[{"food": "rice bowl", "new_food": values, **item}])
    return _log_meal(ctx, args)


def test_a_guessed_weight_is_refused():
    result = _log("rice bowl for dinner", grams=300)
    assert not result.ok and "Call ask_user for the portion" in result.message


def test_a_weight_from_the_entry_or_an_answer_is_fine():
    assert _log("300g rice bowl for dinner", grams=300).ok
    assert _log("rice bowl for dinner", answered="400 g", grams=400).ok
    assert _log("rice bowl for dinner", answered="Use your best estimate", grams=400).ok


def test_an_answer_without_amounts_still_leaves_weights_a_guess():
    result = _log("rice bowl for dinner", answered="rice, chicken and broccoli", grams=200)
    assert not result.ok and "Call ask_user" in result.message


def test_a_whole_item_needs_no_number():
    assert _log("a banana", basis="serving", servings=1).ok


def test_meals_rules_for_dish_estimates_extras_and_cooked_weights():
    guidance = MealsTracker().guidance_for("change")
    assert "log a typical version as separate ingredients" in guidance
    assert "Small extras with no amount (oil, butter" in guidance
    assert "Weights in a dish or meal are cooked weights" in guidance


def test_find_meals_also_reports_a_saved_food_of_that_name():
    from django.utils import timezone

    from agent.contract import ToolContext
    from trackers.meals import services
    from trackers.meals.services import FoodValues
    from trackers.meals.tracker import FindMealsArgs, _find_meals

    ctx = ToolContext(now=timezone.now())
    result = _find_meals(ctx, FindMealsArgs(food="rice bowl", days=90))
    assert "No saved food or recipe has that name" in result.message
    services.save_food("Rice bowl", FoodValues(kcal=150), estimate=True)
    result = _find_meals(ctx, FindMealsArgs(food="rice bowl", days=90))
    assert "It is a saved food" in result.message and result.data["saved_foods"]


def test_meal_rules_are_grouped_and_cover_adding_and_saving_dishes():
    guidance = MealsTracker().guidance_for("change")
    headings = (
        "Order of work for food eaten:",
        "Dishes and recipes:",
        "Names and nutrition:",
        "Amounts and asking:",
        "Raw and cooked:",
        "Meal and time:",
        "Corrections:",
    )
    # Recipes come first: the order of work, then dishes and recipes, before the rest.
    positions = [guidance.index(heading) for heading in headings]
    assert positions == sorted(positions)
    assert "Adding food is always log_meal" in guidance
    assert "copy the dish's foods and amounts into save_recipe" in guidance
    assert "call find_meals first" in guidance

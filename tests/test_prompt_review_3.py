"""Prompt review 3 (Ben, 5 Dec, after PRs 62 to 74)."""

import pytest
from django.utils import timezone

from agent import prompts
from agent.contract import ToolContext
from agent.registry import registry
from agent.runner import analyse_messages
from journal.models import Clarification, Entry, Job
from trackers.activity.models import Activity
from trackers.activity.tracker import LogActivityArgs, _log_activity
from trackers.meals.tracker import LogMealArgs, _log_meal

pytestmark = pytest.mark.django_db


def _job(text, tracker, answer=None, meant=None):
    entry = Entry.objects.create(text=text)
    if meant:
        analyse = Job.objects.create(entry=entry, kind="analyse")
        Clarification.objects.create(
            job=analyse, question="What did you mean?", status="answered", answer=meant
        )
    job = Job.objects.create(entry=entry, kind="task", tracker=tracker, mode="change")
    if answer:
        Clarification.objects.create(
            job=job, question="How long?", tool_call_id="c1", status="answered", answer=answer
        )
    return ToolContext(now=timezone.now(), entry=entry, job=job)


def test_what_you_meant_counts_as_an_amount_given():
    ctx = _job("rcie", "meals", meant="200 g rice")
    values = {"basis": "100g", "kcal": 130, "protein_g": 3, "carbs_g": 28, "fat_g": 0}
    args = LogMealArgs(items=[{"food": "cooked rice", "grams": 200, "new_food": values}])
    assert _log_meal(ctx, args).ok


def test_estimate_on_an_activity_is_marked_as_an_estimate():
    ctx = _job("went climbing", "activity", answer=prompts.ESTIMATE)
    result = _log_activity(ctx, LogActivityArgs(kind="climbing", duration_minutes=90))
    assert result.ok
    activity = Activity.objects.get()
    assert activity.duration_estimated and "~90 min" in result.message


def test_a_given_length_is_not_marked():
    ctx = _job("went climbing", "activity", answer="90 min")
    assert _log_activity(ctx, LogActivityArgs(kind="climbing", duration_minutes=90)).ok
    assert not Activity.objects.get().duration_estimated


def test_gym_never_guesses_and_others_may_estimate():
    gym, out = registry.get("exercise"), registry.get("activity")
    assert gym.fallback_choice == prompts.LEAVE_BLANK
    system = prompts.task_system(
        name=gym.name,
        mode="change",
        guidance=gym.guidance_for("change"),
        fallback=gym.fallback_choice,
        fallback_rule=gym.fallback_rule,
    )
    assert '"Leave it blank" and a box' in system and "Never fill in a number" in system
    assert "best estimate" not in system
    assert out.fallback_choice == prompts.ESTIMATE
    assert "Use your best estimate" in out.change_guidance


def test_analyse_lists_display_names_and_says_mode():
    messages, _ = analyse_messages("hi", timezone.now())
    assert "- exercise (Gym):" in messages[1]["content"]
    assert "- meals:" in messages[1]["content"]  # same name, said once
    assert "Task type" not in messages[0]["content"]

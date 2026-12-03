from datetime import date, datetime

import pytest
from django.utils import timezone

from agent.contract import ToolContext
from agent.llm import AssistantMessage, ScriptedLLM, call
from agent.prompts import TASK_SYSTEM
from tests.test_runner import drain, plan, task
from trackers.exercise import services
from trackers.exercise.models import Set, Workout
from trackers.exercise.tracker import ExerciseTracker

pytestmark = pytest.mark.django_db


def _now():
    return timezone.make_aware(datetime(2026, 12, 3, 2, 0))


def _leg_day():
    workout, _ = services.log_workout(
        day=date(2026, 11, 26),
        name="Leg Day",
        start_time=datetime(1, 1, 1, 17, 16).time(),
        exercises=[
            ("Seated Leg Press (Machine)", [services.SetData(reps=15, weight_kg=100)] * 3),
            ("Hip Abductor (Machine)", [services.SetData(reps=15, weight_kg=52)] * 3),
        ],
        now=_now(),
    )
    return workout


def _tool(name):
    return next(t for t in ExerciseTracker().tools() if t.name == name)


def _run(tool_name, /, **arguments):
    tool = _tool(tool_name)
    return tool.handler(ToolContext(now=_now()), tool.args.model_validate(arguments))


def test_recent_workouts_by_date_shows_ids():
    workout = _leg_day()
    result = _run("recent_workouts", date="2026-11-26")
    assert f"[id {workout.pk}]" in result.data["workouts"][0]
    assert "No workouts on" in _run("recent_workouts", date="2026-11-25").message


def test_delete_workout_tool():
    workout = _leg_day()
    result = _run("delete_workout", workout_id=workout.pk)
    assert result.ok and "Deleted Leg Day" in result.message
    assert not Workout.objects.exists() and not Set.objects.exists()
    with pytest.raises(ValueError, match="No workout has id"):
        _run("delete_workout", workout_id=workout.pk)


def test_update_workout_tool_moves_time_and_renames():
    workout = _leg_day()
    _run("update_workout", workout_id=workout.pk, start_time="18:30", name="Legs")
    workout.refresh_from_db()
    local = timezone.localtime(workout.started_at)
    assert (local.date(), local.strftime("%H:%M"), workout.name) == (
        date(2026, 11, 26),
        "18:30",
        "Legs",
    )


def test_replace_sets_and_remove_exercise_tools():
    workout = _leg_day()
    _run(
        "replace_sets",
        workout_id=workout.pk,
        exercise={"name": "seated leg press (machine)", "sets": [{"reps": 10, "weight_kg": 120}]},
    )
    press = workout.exercises.get(exercise__name="Seated Leg Press (Machine)")
    assert [(s.reps, s.weight_kg) for s in press.sets.all()] == [(10, 120)]
    with pytest.raises(ValueError, match="It has"):
        _run("remove_exercise", workout_id=workout.pk, exercise="Squat")
    _run("remove_exercise", workout_id=workout.pk, exercise="Hip Abductor (Machine)")
    result = _run("remove_exercise", workout_id=workout.pk, exercise="Seated Leg Press (Machine)")
    assert "so it was deleted" in result.message
    assert not Workout.objects.exists()


def test_delete_by_message_end_to_end(enqueue):
    workout = _leg_day()
    entry = enqueue("delete leg day 26th nov")
    client = ScriptedLLM(
        [
            plan(task(1, "Delete the Leg Day workout on 26 November 2026")),
            AssistantMessage(tool_calls=[call("exercise__recent_workouts", date="2026-11-26")]),
            AssistantMessage(tool_calls=[call("exercise__delete_workout", workout_id=workout.pk)]),
            "Deleted Leg Day on 26 Nov.",
        ]
    )
    drain(client)
    assert entry.status == "done"
    assert not Workout.objects.exists()
    tools = [t["function"]["name"] for t in client.calls[1]["tools"]]
    assert "exercise__delete_workout" in tools


def test_prompts_forbid_logging_as_a_stand_in():
    assert "never log a new record to stand for a change or a deletion" in TASK_SYSTEM
    assert "Never call log_workout to change or delete" in ExerciseTracker.guidance


def test_analyse_prompt_offers_edit_and_delete(enqueue):
    enqueue("delete leg day 26th nov")
    client = ScriptedLLM([plan()])
    drain(client)
    system = client.calls[0]["messages"][0]["content"]
    user = client.calls[0]["messages"][1]["content"]
    assert "delete" in system and "correct" in system
    assert "delete_workout" in user and "corrects or deletes" in user


def test_analyse_prompt_keeps_a_session_as_one_task(enqueue):
    enqueue("leg press 3x15 at 100, leg curl 3x12 at 52, hip abductor 3x15 at 52")
    client = ScriptedLLM([plan()])
    drain(client)
    assert "one task per workout session" in client.calls[0]["messages"][1]["content"]

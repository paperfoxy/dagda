from datetime import date, datetime

import pytest
from django.utils import timezone

from agent.contract import ToolContext
from agent.llm import AssistantMessage, ScriptedLLM, call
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


def test_find_workouts_by_date_shows_ids():
    workout = _leg_day()
    result = _run("find_workouts", date="2026-11-26")
    assert f"[id {workout.pk}]" in result.data["workouts"][0]
    assert "No workouts on" in _run("find_workouts", date="2026-11-25").message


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
            AssistantMessage(tool_calls=[call("find_workouts", date="2026-11-26")]),
            AssistantMessage(tool_calls=[call("delete_workout", workout_id=workout.pk)]),
            "Deleted Leg Day on 26 Nov.",
        ]
    )
    drain(client)
    assert entry.status == "done"
    assert not Workout.objects.exists()
    tools = [t["function"]["name"] for t in client.calls[1]["tools"]]
    assert "delete_workout" in tools


def test_prompts_forbid_logging_as_a_stand_in():
    from agent.prompts import CHANGE_RULES

    assert "never record something new to stand for a correction or deletion" in CHANGE_RULES
    assert "look it up first to get its id" in " ".join(CHANGE_RULES.split())


def test_analyse_prompt_offers_edit_and_delete(enqueue):
    enqueue("delete leg day 26th nov")
    client = ScriptedLLM([plan()])
    drain(client)
    system = client.calls[0]["messages"][0]["content"]
    user = client.calls[0]["messages"][1]["content"]
    assert "delete" in system and "correct" in system
    assert "delete_workout" in user and "Tools: log_workout" in user


def test_analyse_prompt_keeps_a_session_as_one_task(enqueue):
    enqueue("leg press 3x15 at 100, leg curl 3x12 at 52, hip abductor 3x15 at 52")
    client = ScriptedLLM([plan()])
    drain(client)
    assert "one task per workout session" in client.calls[0]["messages"][1]["content"]


def test_analyse_schema_limits_trackers_to_enabled_ones(enqueue, settings):
    settings.LLM_ANALYSE_SCHEMA = True
    enqueue("ran 5k")
    client = ScriptedLLM([plan()] * 2)
    drain(client)
    schema = client.calls[0]["schema"]
    task_props = schema["$defs"]["PlannedTask"]["properties"]
    assert task_props["tracker"]["enum"] == [
        "activity",
        "calendar",
        "exercise",
        "goals",
        "meals",
        "sleep",
        "steps",
        "stock",
        "water",
        "weight",
    ]
    assert task_props["mode"]["enum"] == ["change", "ask"]
    assert "Reply with JSON only" in client.calls[0]["messages"][0]["content"]


def test_analyse_without_the_schema_grammar(enqueue, settings):
    """For Qwen4: with the grammar and thinking off it answered {"tasks":[]} to
    "went on a walk" (5 Dec); asked in the prompt only, it records the walk."""
    enqueue("ran 5k")  # LLM_ANALYSE_SCHEMA is off by default
    client = ScriptedLLM([plan()] * 2)
    drain(client)
    first = client.calls[0]
    assert first["kind"] == "chat" and first["tools"] == []
    assert "Reply with JSON only" in first["messages"][0]["content"]
    assert "- activity (Out and about):" in first["messages"][1]["content"]


def test_ask_tasks_get_ask_rules_only(enqueue, monkeypatch):
    _leg_day()
    # "Last workout" looks 30 days back, and leg day is a fixed date
    then = timezone.make_aware(datetime(2026, 12, 3, 2, 0))
    monkeypatch.setattr("django.utils.timezone.now", lambda: then)
    entry = enqueue("how many workouts this week?")
    client = ScriptedLLM(
        [
            plan(task(1, "How many workouts this week?", mode="ask")),
            "One.",
        ]
    )
    drain(client)
    system = client.calls[1]["messages"][0]["content"]
    assert "You can only look data up" in system
    assert "new_session" not in system and "log_workout" not in system
    assert "3 × 15 reps @ 100 kg" in client.calls[1]["messages"][1]["content"]
    assert entry.status == "done"


def test_later_tasks_see_earlier_tool_results(enqueue):
    from tests.test_runner import BENCH

    enqueue("bench 3x8 at 60, how many workouts this week?")
    client = ScriptedLLM(
        [
            plan(
                task(1, "Record bench 3x8 at 60 kg today"),
                task(2, "How many workouts this week?", mode="ask", depends_on=[1]),
            ),
            AssistantMessage(tool_calls=[call("log_workout", **BENCH)]),
            "Logged.",
            "One.",
        ]
    )
    drain(client)
    user = client.calls[3]["messages"][1]["content"]
    assert "- Task 1 (exercise): Logged." in user
    assert "tool: Logged Push on" in user and "3 × 8 reps @ 60 kg" in user


def test_group_sets_labels():
    sets = [
        Set(reps=10, weight_kg=40, kind=Set.Kind.WARMUP),
        Set(reps=8, weight_kg=60),
        Set(reps=8, weight_kg=60),
        Set(reps=6, weight_kg=65),
        Set(distance_m=5000, duration_s=1620),
    ]
    assert services.group_sets(sets) == (
        "1 × 10 reps @ 40 kg (warm-up), 2 × 8 reps @ 60 kg, 1 × 6 reps @ 65 kg, 1 × 5 km in 27:00"
    )

import json

import pytest

from agent.llm import AssistantMessage, LLMError, LLMUnavailable, ScriptedLLM, call
from journal import queue
from journal.models import Job
from journal.worker import process_one
from trackers.exercise.models import Set, Workout

pytestmark = pytest.mark.django_db


def plan(*tasks):
    return json.dumps({"tasks": list(tasks)})


def task(id, instruction, tracker="exercise", mode="change", depends_on=()):
    return {
        "id": id,
        "tracker": tracker,
        "mode": mode,
        "instruction": instruction,
        "depends_on": list(depends_on),
    }


BENCH = {
    "date": "today",
    "name": "Push",
    "exercises": [{"name": "Bench Press (Barbell)", "sets": [{"reps": 8, "weight_kg": 60}] * 3}],
}


def drain(client):
    count = 0
    while process_one(client, "test"):
        count += 1
        assert count < 50
    return count


def test_full_pipeline_with_dependent_ask_task(enqueue):
    entry = enqueue("bench 3x8 at 60, how many workouts this week?")
    client = ScriptedLLM(
        [
            plan(
                task(1, "Log bench press 3x8 at 60 kg today"),
                task(2, "How many workouts this week?", mode="ask", depends_on=[1]),
            ),
            AssistantMessage(tool_calls=[call("log_workout", **BENCH)]),
            "Logged bench press, 3 sets.",
            AssistantMessage(tool_calls=[call("find_workouts", days=7)]),
            "One workout this week.",
        ]
    )
    assert drain(client) == 3
    t1, t2 = entry.jobs.filter(kind="task").order_by("plan_ref")
    assert t1.status == t2.status == Job.Status.DONE
    assert t2.result == "One workout this week."
    assert entry.status == "done"
    workout = Workout.objects.get()
    assert workout.source_entry == entry
    assert Set.objects.filter(weight_kg=60, reps=8).count() == 3
    # the dependent task saw the first task's result and only read tools
    ask_call = client.calls[3]
    assert "Logged bench press, 3 sets." in ask_call["messages"][1]["content"]
    assert [t["function"]["name"] for t in ask_call["tools"]] == ["find_workouts", "ask_user"]
    # the analyse prompt carried the date and the tracker list
    assert "Current date and time" in client.calls[0]["messages"][1]["content"]
    assert "- exercise:" in client.calls[0]["messages"][1]["content"]


def test_blocked_task_waits_for_its_input(enqueue):
    entry = enqueue("x")
    client = ScriptedLLM([plan(task(1, "a"), task(2, "b", depends_on=[1]))])
    process_one(client)
    second = entry.jobs.get(plan_ref=2)
    assert second.status == Job.Status.BLOCKED
    assert list(second.depends_on.values_list("plan_ref", flat=True)) == [1]


def test_empty_plan_means_nothing_to_record(enqueue):
    entry = enqueue("hello")
    client = ScriptedLLM([plan(), plan()])
    process_one(client)
    job = entry.jobs.get()
    assert job.status == Job.Status.DONE
    assert job.result == "Nothing to record."
    assert entry.status == "done"
    # an empty list is checked once before the entry closes
    assert len(client.calls) == 2
    assert "Your task list is empty" in client.calls[1]["messages"][-1]["content"]


def test_empty_plan_recheck_can_find_tasks(enqueue):
    """The 5 Dec bug: brigit answered {"tasks":[]} to a meal. The recheck gives it a
    second look before the entry closes with nothing logged."""
    entry = enqueue("2 eggs and toast for breakfast")
    client = ScriptedLLM(
        ['{"tasks":[]}', plan(task(1, "Log 2 eggs and toast for breakfast", tracker="meals"))]
    )
    process_one(client)
    assert entry.jobs.get(kind="analyse").result == "Split into 1 task."
    assert entry.jobs.get(kind="task").tracker == "meals"


def test_walk_in_a_json_fence_is_recorded(enqueue):
    """The reply Qwen4 gives without a grammar: fenced JSON, read as the plan."""
    entry = enqueue("went on a walk")
    fenced = (
        "```json\n"
        '{"tasks":[{"id":1,"tracker":"activity","mode":"change",'
        '"instruction":"Record a walk.","depends_on":[]}]}\n```'
    )
    process_one(ScriptedLLM([fenced]))
    task_job = entry.jobs.get(kind="task")
    assert (task_job.tracker, task_job.instruction) == ("activity", "Record a walk.")


def test_plan_without_the_task_list_is_asked_again(enqueue):
    entry = enqueue("went on a walk")
    client = ScriptedLLM(["{}", plan(task(1, "Record a walk.", tracker="activity"))])
    process_one(client)
    assert entry.jobs.get(kind="task").tracker == "activity"
    assert "not valid" in client.calls[1]["messages"][-1]["content"]


def test_plan_schema_requires_the_task_list():
    from agent.runner import plan_schema

    schema = plan_schema({"meals"})
    assert schema["required"] == ["tasks"]
    task_schema = schema["$defs"]["PlannedTask"]
    assert task_schema["properties"]["tracker"]["enum"] == ["meals"]


def test_analyse_fails_loudly_with_no_trackers(enqueue, settings):
    settings.DAGDA_TRACKERS = ["gym"]  # a slug that does not exist
    entry = enqueue("bench 3x8 at 60")
    client = ScriptedLLM([])
    process_one(client)
    job = entry.jobs.get()
    assert job.status == Job.Status.FAILED
    assert "DAGDA_TRACKERS" in job.error
    assert client.calls == []


def test_invalid_plan_gets_one_retry(enqueue):
    entry = enqueue("x")
    client = ScriptedLLM(["not json", plan(task(1, "a"))])
    process_one(client)
    assert entry.jobs.get(kind="analyse").status == Job.Status.DONE
    assert "not valid" in client.calls[1]["messages"][-1]["content"]


@pytest.mark.parametrize(
    "bad",
    [
        plan(task(1, "a", tracker="nope")),
        plan(task(1, "a", depends_on=[2]), task(2, "b")),
        plan(task(1, "a"), task(1, "b")),
    ],
)
def test_invalid_plan_twice_fails(enqueue, bad):
    entry = enqueue("x")
    process_one(ScriptedLLM([bad, bad]))
    job = entry.jobs.get()
    assert job.status == Job.Status.FAILED
    assert "invalid twice" in job.error
    assert entry.status == "failed"


def _run_single_task(enqueue, replies, instruction="Log bench"):
    entry = enqueue("bench 3x5 at 60")
    client = ScriptedLLM([plan(task(1, instruction)), *replies])
    drain(client)
    return entry.jobs.get(kind="task"), client


def test_tool_errors_go_back_to_the_model(enqueue):
    job, client = _run_single_task(
        enqueue,
        [
            AssistantMessage(tool_calls=[call("log_workout", exercises=[])]),
            AssistantMessage(tool_calls=[call("exercise__missing")]),
            AssistantMessage(tool_calls=[call("log_workout", **BENCH)]),
            "Done.",
        ],
    )
    assert job.status == Job.Status.DONE
    logs = list(job.tool_calls.values_list("ok", "message"))
    assert [ok for ok, _ in logs] == [False, False, True]
    assert "Invalid arguments" in logs[0][1]
    assert "Unknown tool" in logs[1][1]
    tool_reply = json.loads(client.calls[2]["messages"][-1]["content"])
    assert tool_reply["ok"] is False


def test_bad_json_arguments_are_reported(enqueue):
    from agent.llm import ToolCall

    job, _ = _run_single_task(
        enqueue,
        [
            AssistantMessage(tool_calls=[ToolCall("c1", "log_workout", "{oops")]),
            AssistantMessage(tool_calls=[call("log_workout", **BENCH)]),
            "Done.",
        ],
    )
    assert job.status == Job.Status.DONE
    assert "not valid JSON" in job.tool_calls.first().message


def test_failed_tool_writes_nothing(enqueue):
    bad = {**BENCH, "date": "2099-01-01"}
    job, _ = _run_single_task(
        enqueue,
        [
            AssistantMessage(tool_calls=[call("log_workout", **bad)]),
            "I could not log it.",
        ],
    )
    assert Workout.objects.count() == 0
    assert "future" in job.tool_calls.get().message


def test_task_gives_up_after_max_rounds(enqueue):
    replies = [AssistantMessage(tool_calls=[call("exercise__missing")])] * 10
    job, _ = _run_single_task(enqueue, replies)
    assert job.status == Job.Status.FAILED
    assert "No result after 10 rounds" in job.error
    assert "Last error: Unknown tool" in job.error


def test_final_reply_without_text_uses_tool_results(enqueue):
    job, _ = _run_single_task(
        enqueue,
        [
            AssistantMessage(tool_calls=[call("log_workout", **BENCH)]),
            "",
        ],
    )
    assert job.status == Job.Status.DONE
    assert job.result.startswith("Logged Push")


def test_llm_unavailable_retries_and_resumes_without_repeating_tools(enqueue, now):
    entry = enqueue("bench 3x5 at 60")
    client = ScriptedLLM(
        [
            plan(task(1, "Log bench")),
            AssistantMessage(tool_calls=[call("log_workout", **BENCH)]),
            LLMUnavailable("brigit is off"),
        ]
    )
    drain(client)
    job = entry.jobs.get(kind="task")
    assert job.status == Job.Status.QUEUED
    assert job.available_at is not None
    assert "brigit is off" in job.error
    # later, brigit is back: the task carries on from where it stopped
    Job.objects.filter(id=job.id).update(available_at=None)
    client.replies = ["Logged it."]
    drain(client)
    job.refresh_from_db()
    assert job.status == Job.Status.DONE
    assert Workout.objects.count() == 1
    assert client.calls[-1]["messages"][-1]["role"] == "tool"


def test_other_llm_errors_fail_the_job(enqueue):
    entry = enqueue("x")
    process_one(ScriptedLLM([LLMError("bad request")]))
    assert entry.jobs.get().status == Job.Status.FAILED


def test_failed_task_skips_its_dependents_but_not_siblings(enqueue):
    entry = enqueue("x")
    client = ScriptedLLM(
        [
            plan(task(1, "a"), task(2, "b", depends_on=[1]), task(3, "c")),
            LLMError("broken"),
            "Did c.",
        ]
    )
    drain(client)
    statuses = dict(entry.jobs.filter(kind="task").values_list("plan_ref", "status"))
    assert statuses == {1: "failed", 2: "skipped", 3: "done"}
    assert entry.status == "partial"


def test_thinking_flags_follow_settings(enqueue, settings):
    settings.LLM_THINKING_ANALYSE = True
    settings.LLM_THINKING_TASKS = False
    _, client = _run_single_task(enqueue, ["Nothing to do."])
    assert client.calls[0]["thinking"] is True
    assert client.calls[1]["thinking"] is False


def test_task_prompt_prefix_is_stable(enqueue):
    _, c1 = _run_single_task(enqueue, ["ok"], instruction="first")
    _, c2 = _run_single_task(enqueue, ["ok"], instruction="second")
    assert c1.calls[1]["messages"][0] == c2.calls[1]["messages"][0]
    assert c1.calls[1]["tools"] == c2.calls[1]["tools"]


def test_heartbeat_extends_lease(enqueue, now):
    entry = enqueue("x")
    job = entry.jobs.get()
    queue.claim_next("w", now)
    job.refresh_from_db()
    old = job.locked_until
    queue.heartbeat(job, now + queue.LEASE)
    job.refresh_from_db()
    assert job.locked_until > old

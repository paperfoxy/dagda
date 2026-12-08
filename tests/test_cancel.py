"""Cancelling an entry while it runs, and stopping one task (Ben, 5 Dec): cancelling an
entry kills and unlogs the whole thing; stopping a task undoes only what that task
logged and leaves the rest of the entry alone."""

import pytest
from django.urls import reverse

from agent.llm import AssistantMessage, ScriptedLLM, call
from journal import queue
from journal.models import Clarification, Entry, Job
from tests.test_clarifications import PASTA, _ask
from tests.test_runner import BENCH, drain, plan, task
from trackers.exercise.models import Set, Workout
from trackers.meals.models import MealItem

pytestmark = pytest.mark.django_db

SQUAT = {
    "date": "today",
    "name": "Legs",
    "exercises": [{"name": "Squat (Barbell)", "sets": [{"reps": 5, "weight_kg": 100}] * 3}],
}


class Interrupting(ScriptedLLM):
    """Plays back replies, but runs `during(n)` while answering call number n, as if the
    person pressed a key while brigit was thinking."""

    def __init__(self, replies, during):
        super().__init__(replies)
        self.during = during
        self.n = 0

    def chat(self, messages, tools, *, thinking):
        self.n += 1
        self.during(self.n)
        return super().chat(messages, tools, thinking=thinking)


def _two_tasks(entry):
    return plan(task(1, "Log bench"), task(2, "Log squats"))


def test_cancel_before_it_starts(enqueue):
    entry = enqueue()
    assert entry.can_cancel
    assert queue.cancel(entry) == 0
    entry.refresh_from_db()
    assert entry.status == "cancelled"
    assert entry.jobs.get().status == Job.Status.CANCELLED
    assert queue.claim_next("w") is None
    with pytest.raises(ValueError):
        queue.cancel(entry)


def test_cancel_mid_call_unlogs_everything_and_writes_nothing_more(enqueue):
    entry = enqueue("bench 3x8 at 60 then squats 3x5 at 100")

    def during(n):
        if n == 4:  # task 2's first call: task 1 has already logged bench
            queue.cancel(Entry.objects.get(pk=entry.pk))

    client = Interrupting(
        [
            _two_tasks(entry),
            AssistantMessage(tool_calls=[call("log_workout", **BENCH)]),
            "Logged bench.",
            AssistantMessage(tool_calls=[call("log_workout", **SQUAT)]),
            "Logged squats.",
        ],
        during,
    )
    drain(client)
    assert entry.jobs.get(plan_ref=1).tool_calls.get().ok  # bench really was logged first
    entry.refresh_from_db()
    assert entry.status == "cancelled"
    assert not Set.objects.exists() and not Workout.objects.exists()  # bench unlogged too
    t1, t2 = entry.jobs.filter(kind="task").order_by("plan_ref")
    assert t1.status == Job.Status.DONE
    assert t2.status == Job.Status.CANCELLED
    assert not t2.tool_calls.exists()  # the squats brigit asked for were never written
    assert t2.llm_calls.get().error == ""  # the hang-up isn't shown as a failed call


def test_cancel_while_analysing_makes_no_tasks(enqueue):
    entry = enqueue()

    def during(n):
        if n == 1:
            queue.cancel(Entry.objects.get(pk=entry.pk))

    drain(Interrupting([_two_tasks(entry)], during))
    assert list(entry.jobs.values_list("kind", "status")) == [("analyse", "cancelled")]


def test_cancel_dismisses_open_questions(enqueue):
    entry = enqueue("bowl of pasta")
    drain(ScriptedLLM([plan(task(1, "Record pasta", tracker="meals")), _ask()]))
    assert entry.status == "needs_input" and entry.can_cancel
    queue.cancel(entry)
    assert Clarification.objects.get().status == Clarification.Status.DISMISSED
    assert not queue.open_questions().exists()


def test_stop_a_running_task_undoes_only_its_part(enqueue):
    entry = enqueue("bench 3x8 at 60 then squats 3x5 at 100")

    def during(n):
        if n == 5:  # task 2's second call, after it logged squats
            queue.stop_task(entry.jobs.get(plan_ref=2))

    client = Interrupting(
        [
            _two_tasks(entry),
            AssistantMessage(tool_calls=[call("log_workout", **BENCH)]),
            "Logged bench.",
            AssistantMessage(tool_calls=[call("log_workout", **SQUAT)]),
            "Logged squats.",
        ],
        during,
    )
    drain(client)
    t1, t2 = entry.jobs.filter(kind="task").order_by("plan_ref")
    assert t1.status == Job.Status.DONE
    assert t2.status == Job.Status.CANCELLED and t2.error == queue.STOPPED
    names = set(Set.objects.values_list("workout_exercise__exercise__name", flat=True))
    assert names == {"Bench Press (Barbell)"}
    entry.refresh_from_db()
    assert entry.status == "done"  # a stopped task isn't a failure


def test_stop_a_waiting_task_skips_what_depends_on_it(enqueue):
    entry = enqueue()
    drain(
        ScriptedLLM(
            [plan(task(1, "Log bench"), task(2, "Then squats", depends_on=[1]), task(3, "Rows"))]
        )
    )  # the script runs out after the plan, so tasks stay queued for us to stop
    t1 = entry.jobs.get(plan_ref=1)
    Job.objects.filter(kind="task").update(status=Job.Status.QUEUED)
    Job.objects.filter(plan_ref=2).update(status=Job.Status.BLOCKED)
    queue.stop_task(t1)
    statuses = dict(entry.jobs.filter(kind="task").values_list("plan_ref", "status"))
    assert statuses == {1: "cancelled", 2: "skipped", 3: "queued"}
    with pytest.raises(ValueError):
        queue.stop_task(entry.jobs.get(plan_ref=1))
    with pytest.raises(ValueError):
        queue.stop_task(entry.jobs.get(kind="analyse"))


def test_stop_a_task_waiting_on_a_question_removes_what_it_logged(enqueue):
    entry = enqueue("250 g pasta for dinner")
    drain(
        ScriptedLLM(
            [
                plan(task(1, "Record pasta", tracker="meals")),
                AssistantMessage(tool_calls=[call("log_meal", meal="dinner", items=[PASTA])]),
                _ask("Any sauce?"),
            ]
        )
    )
    job = entry.jobs.get(kind="task")
    assert job.status == Job.Status.NEEDS_INPUT
    assert MealItem.objects.filter(source_job=job).count() == 1
    assert queue.stop_task(job) == 1
    assert not MealItem.objects.exists()
    assert Clarification.objects.get().status == Clarification.Status.DISMISSED


def test_stale_stopped_job_is_finished_not_retried(enqueue, now):
    entry = enqueue()
    job = queue.claim_next("w", now)
    queue.cancel(entry)
    assert Job.objects.get(pk=job.pk).status == Job.Status.RUNNING  # the worker finishes it
    queue.release_stale(now + queue.LEASE * 2)
    assert Job.objects.get(pk=job.pk).status == Job.Status.CANCELLED


def test_rerun_after_cancel_starts_fresh(enqueue):
    entry = enqueue()
    queue.cancel(entry)
    queue.rerun(Entry.objects.get(pk=entry.pk))
    entry.refresh_from_db()
    assert entry.cancelled_at is None and entry.status == "queued"


def test_keys_show_while_it_runs(logged_in, enqueue):
    entry = enqueue()
    page = logged_in.get(entry.get_absolute_url()).content.decode()
    assert "Cancel entry" in page and "Keep going" in page
    assert "Stop this entry" in page
    # Ben: only on the entry page, not the bell's Entries tab or History
    cancel_url = reverse("entry_action", args=[entry.pk, "cancel"])
    assert cancel_url not in logged_in.get(reverse("dashboard")).content.decode()
    assert cancel_url not in logged_in.get(reverse("history")).content.decode()


def test_cancel_and_stop_views(logged_in, enqueue):
    entry = enqueue()
    url = reverse("entry_action", args=[entry.pk, "cancel"]) + "?from=dashboard"
    assert logged_in.post(url).url == reverse("dashboard")
    entry.refresh_from_db()
    assert entry.status == "cancelled"
    page = logged_in.get(entry.get_absolute_url()).content.decode()
    assert "Cancel entry" not in page and "Cancelled" in page

    other = enqueue("squats")
    job = Job.objects.create(entry=other, kind="task", tracker="exercise", mode="change")
    assert logged_in.post(reverse("stop_task", args=[job.pk])).url == other.get_absolute_url()
    assert Job.objects.get(pk=job.pk).status == Job.Status.CANCELLED


def test_restart_a_stopped_task_brings_back_what_was_skipped_behind_it(enqueue):
    entry = enqueue("bench 3x8 at 60 then squats 3x5 at 100")
    drain(ScriptedLLM([plan(task(1, "Log bench"), task(2, "Then squats", depends_on=[1]))]))
    t1, t2 = entry.jobs.filter(kind="task").order_by("plan_ref")
    Job.objects.filter(pk=t1.pk).update(status=Job.Status.QUEUED)
    queue.stop_task(t1)
    assert Job.objects.get(pk=t2.pk).status == Job.Status.SKIPPED
    t1 = Job.objects.get(pk=t1.pk)
    assert t1.can_restart
    queue.restart_task(t1)
    t1, t2 = entry.jobs.filter(kind="task").order_by("plan_ref")
    assert (t1.status, t2.status) == (Job.Status.QUEUED, Job.Status.BLOCKED)
    assert t1.cancelled_at is None and t1.error == "" and not t2.error
    drain(
        ScriptedLLM(
            [
                AssistantMessage(tool_calls=[call("log_workout", **BENCH)]),
                "Logged bench.",
                AssistantMessage(tool_calls=[call("log_workout", **SQUAT)]),
                "Logged squats.",
            ]
        )
    )
    entry.refresh_from_db()
    assert entry.status == "done" and Set.objects.count() == 6
    with pytest.raises(ValueError):
        queue.restart_task(entry.jobs.get(plan_ref=1))


def test_tasks_cancelled_with_their_entry_cant_be_restarted(enqueue):
    entry = enqueue()
    job = Job.objects.create(entry=entry, kind="task", tracker="exercise", mode="change")
    queue.cancel(entry)
    assert not Job.objects.get(pk=job.pk).can_restart


def test_restart_key_on_the_entry_page(logged_in, enqueue):
    entry = enqueue()
    Job.objects.filter(entry=entry).update(status=Job.Status.DONE)
    job = Job.objects.create(entry=entry, kind="task", tracker="exercise", mode="change")
    queue.stop_task(job)
    page = logged_in.get(entry.get_absolute_url()).content.decode()
    assert "Stopped tasks" in page and "Restart task" in page
    url = reverse("restart_task", args=[job.pk])
    assert logged_in.post(url).url == entry.get_absolute_url()
    assert Job.objects.get(pk=job.pk).status == Job.Status.QUEUED

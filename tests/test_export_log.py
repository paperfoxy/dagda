import pytest
from django.core.management import call_command
from django.urls import reverse

from agent.llm import AssistantMessage, ScriptedLLM, call
from journal import export, queue
from journal.models import Entry
from tests.test_runner import BENCH, drain, plan, task

pytestmark = pytest.mark.django_db


def good(enqueue):
    entry = enqueue("bench 3x8 at 60")
    drain(
        ScriptedLLM(
            [
                plan(task(1, "Log bench press")),
                AssistantMessage(tool_calls=[call("log_workout", **BENCH)]),
                "Logged bench press.",
            ]
        )
    )
    return entry


def lost(enqueue):
    """brigit asked in plain words. Before 0.9.8 that ended as done, nothing saved."""
    entry = enqueue("had pasta for lunch")
    drain(
        ScriptedLLM(
            [
                plan(task(1, "Log pasta", tracker="meals")),
                AssistantMessage(tool_calls=[call("find_foods", name="pasta")]),
                "How much pasta was it?",
                "How much pasta was it?",
            ]
        )
    )
    entry.jobs.filter(kind="task").update(status="done", error="")
    return entry


def test_good_entry_has_no_flags_and_shows_what_was_saved(enqueue):
    assert export.flags(good(enqueue)) == []
    text = export.build(14)
    assert "> bench 3x8 at 60" in text
    assert "- ok log_workout" in text
    assert "Saved in Gym" in text
    assert "Your task (change): Log bench press" in text


def test_nothing_saved_is_flagged(enqueue):
    good(enqueue)
    assert export.flags(Entry.objects.get(pk=lost(enqueue).pk)) == ["finished with nothing saved"]
    text = export.build(14, only_flagged=True)
    assert "had pasta for lunch" in text and "How much pasta was it?" in text
    assert "bench 3x8" not in text
    assert "2 entries, 1 of them shown" in text


def test_questions_and_refusals_are_shown(enqueue):
    entry = enqueue("did some bench")
    drain(
        ScriptedLLM(
            [
                plan(task(1, "Log bench press")),
                AssistantMessage(tool_calls=[call("log_workout", **BENCH)]),
                AssistantMessage(tool_calls=[call("ask_user", question="How many sets?")]),
            ]
        )
    )
    assert export.flags(entry) == ["asked a question", "a tool refused"]
    text = export.build(14)
    assert "- REFUSED log_workout" in text
    assert "- Question: How many sets?" in text and "- Answer: (open)" in text
    queue.dismiss(entry.jobs.get(kind="task").clarifications.get())
    assert "question dismissed" in export.flags(entry)


def test_old_entries_are_left_out(enqueue, now):
    entry = enqueue("ancient")
    type(entry).objects.filter(pk=entry.pk).update(created_at=now - export.timedelta(days=20))
    assert "ancient" not in export.build(14)
    assert "ancient" in export.build(30)


def test_download(logged_in, enqueue):
    good(enqueue)
    lost(enqueue)
    page = logged_in.get(reverse("settings_section", args=["brigit"])).content.decode()
    assert reverse("export_log") in page
    response = logged_in.get(reverse("export_log"), {"days": "7", "flagged": "on"})
    assert "attachment" in response["Content-Disposition"]
    assert "had pasta" in response.content.decode()
    assert "bench 3x8" not in response.content.decode()
    assert logged_in.get(reverse("export_log"), {"days": "lots"}).status_code == 200


def test_download_needs_login(client):
    assert client.get(reverse("export_log")).status_code == 302


def test_command_writes_a_file(enqueue, tmp_path):
    good(enqueue)
    out = tmp_path / "log.md"
    call_command("export_log", "--days", "3", "-o", str(out))
    assert "bench 3x8 at 60" in out.read_text()

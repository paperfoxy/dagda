import re

import pytest
from django.core.management import call_command
from django.urls import reverse

from journal import queue
from journal.models import Clarification, Entry, Job
from tests import llm_fakes

pytestmark = pytest.mark.django_db


def test_posting_text_creates_entry_and_job(logged_in, user):
    response = logged_in.post(reverse("dashboard"), {"text": "  ran 5k in 27 minutes  "})
    entry = Entry.objects.get()
    assert response.status_code == 302
    assert response.url == reverse("dashboard")  # stays on the dashboard
    assert entry.text == "ran 5k in 27 minutes"
    assert entry.user == user
    assert entry.jobs.get().kind == Job.Kind.ANALYSE


def test_empty_text_is_rejected(logged_in):
    response = logged_in.post(reverse("dashboard"), {"text": "   "})
    assert response.status_code == 200
    assert Entry.objects.count() == 0


def test_entry_page_polls_while_processing(logged_in):
    logged_in.post(reverse("dashboard"), {"text": "ran 5k"})
    entry = Entry.objects.get()
    live = reverse("entry_live", args=[entry.pk])
    response = logged_in.get(entry.get_absolute_url())
    assert f'hx-get="{live}"'.encode() in response.content
    assert b"ran 5k" in response.content
    assert b"htmx-2.0.4.min.js" in response.content
    # the polled part has no page around it, and stops polling once done
    part = logged_in.get(live).content
    assert b"<html" not in part and b"hx-get" in part
    queue.complete(entry.jobs.get(), "Nothing to record.")
    assert b"hx-get" not in logged_in.get(live).content


def test_dashboard_polls_while_an_entry_is_active(logged_in, enqueue):
    entry = enqueue("bench")
    live = reverse("dashboard_live")
    assert f'hx-get="{live}"'.encode() in logged_in.get(reverse("dashboard")).content
    part = logged_in.get(live).content.decode()
    assert "<html" not in part and "widget-meals" in part
    queue.complete(entry.jobs.get(), "Nothing to record.")
    assert "hx-get" not in logged_in.get(live).content.decode()


def test_questions_are_answered_in_the_bell_drawer(logged_in, enqueue):
    entry = enqueue("bench")
    job = Job.objects.create(entry=entry, kind=Job.Kind.TASK, status=Job.Status.NEEDS_INPUT)
    Clarification.objects.create(job=job, question="How heavy?", tool_call_id="c1")
    part = logged_in.get(reverse("dashboard_live")).content.decode()
    assert "How heavy?" not in part  # questions moved to the bell's drawer
    drawer = logged_in.get(reverse("dashboard")).content.decode()
    assert "How heavy?" in drawer and 'hx-target="#qp-list"' in drawer
    swapped = logged_in.post(
        reverse("answer_question", args=[Clarification.objects.get().pk]),
        {"answer": "60 kg"},
        HTTP_HX_REQUEST="true",
    )
    assert "How heavy?" not in swapped.content.decode()
    assert '"questions-changed"' in swapped["HX-Trigger"]


def test_dashboard_shows_the_queue_not_recent_entries(logged_in, enqueue):
    enqueue("bench 3x8 at 60")
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert "Recent entries" not in page
    assert 'class="qdivider"' in page
    assert "bench 3x8 at 60" in page and "Analyse" in page
    assert f'data-queue-url="{reverse("queue_live")}"' in page


def test_queue_has_every_unfinished_job_in_arrival_order(logged_in, enqueue):
    first = enqueue("ran 5k")
    second = enqueue("porridge for breakfast")
    analyse = first.jobs.get()
    queue.complete(analyse, "Split into one task.")
    task = Job.objects.create(
        entry=first, kind=Job.Kind.TASK, tracker="exercise", instruction="Log a 5k run"
    )
    waiting = Job.objects.create(
        entry=first, kind=Job.Kind.TASK, tracker="meals", status=Job.Status.BLOCKED
    )
    waiting.depends_on.add(task)
    asking = Job.objects.create(
        entry=second, kind=Job.Kind.TASK, tracker="meals", status=Job.Status.NEEDS_INPUT
    )
    part = logged_in.get(reverse("queue_live")).content.decode()
    assert "<html" not in part
    ids = [int(x) for x in re.findall(r'data-job="(\d+)"', part)]
    # analyse and task jobs alike, not grouped by entry, finished ones gone
    assert ids == [second.jobs.get(kind="analyse").pk, task.pk, waiting.pk, asking.pk]
    assert analyse.pk not in ids
    assert 'data-count="4"' in part
    assert "Log a 5k run" in part and "ph-barbell" in part and "ph-fork-knife" in part
    assert f"waits for #{task.pk}" in part and "waiting on you" in part


def test_empty_queue_renders_an_empty_list(logged_in):
    part = logged_in.get(reverse("queue_live")).content.decode()
    assert 'data-count="0" aria-live="polite"></ol>' in part


def test_run_worker_once(enqueue, settings, capsys):
    settings.DAGDA_LLM_CLIENT = "tests.llm_fakes.empty_plan"
    entry = enqueue("hello there")
    call_command("run_worker", "--once")
    assert "Processed 1 job(s)." in capsys.readouterr().out
    assert entry.jobs.get().clarifications.get().choices == []
    assert llm_fakes  # imported for the dotted path


def test_logging_with_htmx_stays_put_and_tells_the_page(logged_in):
    response = logged_in.post(reverse("dashboard"), {"text": "ran 5k"}, HTTP_HX_REQUEST="true")
    assert response.status_code == 204
    assert response["HX-Trigger"] == "dagda:logged"
    assert Entry.objects.get().text == "ran 5k"


def test_empty_log_with_htmx_is_refused(logged_in):
    response = logged_in.post(reverse("dashboard"), {"text": " "}, HTTP_HX_REQUEST="true")
    assert response.status_code == 422
    assert not Entry.objects.exists()


def test_log_bar_posts_with_htmx(logged_in):
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert f'hx-post="{reverse("dashboard")}"' in page and 'hx-swap="none"' in page


def test_back_link_goes_to_the_usual_parent(logged_in, enqueue):
    entry = enqueue("ran 5k")
    page = logged_in.get(entry.get_absolute_url()).content.decode()
    assert f'class="back roundkey" href="{reverse("history")}"' in page


def test_back_link_returns_where_you_came_from(logged_in, enqueue):
    entry = enqueue("ran 5k")
    url = entry.get_absolute_url()
    page = logged_in.get(url + "?from=dashboard").content.decode()
    assert f'class="back roundkey" href="{reverse("dashboard")}"' in page
    page = logged_in.get(url + "?from=history&page=3").content.decode()
    assert f'class="back roundkey" href="{reverse("history")}?page=3"' in page
    # anything else falls back to the usual parent
    page = logged_in.get(url + "?from=https://example.com").content.decode()
    assert f'class="back roundkey" href="{reverse("history")}"' in page


def test_queue_and_history_links_say_where_they_came_from(logged_in, enqueue):
    entry = enqueue("ran 5k")
    assert "?from=dashboard" in logged_in.get(reverse("queue_live")).content.decode()
    history = logged_in.get(reverse("history")).content.decode()
    assert f"{entry.get_absolute_url()}?from=history" in history


def test_undo_from_history_returns_to_history(logged_in, enqueue):
    entry = enqueue("ran 5k")
    queue.complete(entry.jobs.get(), "Nothing to record.")
    url = reverse("entry_action", args=[entry.pk, "undo"]) + "?from=history&page=2"
    response = logged_in.post(url)
    assert response.status_code == 302
    assert response.url == reverse("history") + "?page=2"


def test_a_failed_task_sends_an_alert_and_nothing_else_changes(logged_in, enqueue):
    from journal.models import Alert

    entry = enqueue("pasta for tea")
    job = Job.objects.create(entry=entry, kind=Job.Kind.TASK, tracker="meals")
    queue.fail(job, "boom")
    job.refresh_from_db()
    assert job.status == Job.Status.FAILED and job.error == "boom"
    alert = Alert.objects.get()
    assert alert.level == "error" and "Meals task failed" in alert.text
    assert alert.url == entry.get_absolute_url()
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert "has-error" in page and "Meals task failed" in page


def test_each_failed_call_and_the_failure_get_their_own_sub_card(logged_in, enqueue):
    from journal.models import LLMCallLog

    entry = enqueue("pasta for tea")
    job = Job.objects.create(entry=entry, kind=Job.Kind.TASK, tracker="meals")
    for n in (1, 2):
        LLMCallLog.objects.create(job=job, kind="chat", error=f"timeout {n}")
    queue.fail(job, "gave up after 2 tries")
    page = logged_in.get(entry.get_absolute_url()).content.decode()
    assert page.count("brigit call failed") == 2
    assert "timeout 1" in page and "timeout 2" in page
    assert page.count("en-fail") >= 1 and "gave up after 2 tries" in page


def test_the_bell_state_lists_new_questions_and_alerts_without_a_reload(logged_in, enqueue):
    from journal.models import Alert, Clarification

    entry = enqueue("pasta for tea")
    job = Job.objects.create(entry=entry, kind=Job.Kind.TASK, tracker="meals")
    q = Clarification.objects.create(job=job, question="How much pasta?", choices=["100 g"])
    Alert.objects.create(text="Meal saved.")
    state = logged_in.get(reverse("bell_state")).json()
    assert state["questions"] == [q.pk] and state["alerts"] == 1 and not state["error"]
    assert (
        'id="qp-list"' in state["questions_html"] and "How much pasta?" in state["questions_html"]
    )
    assert 'id="qa-list"' in state["alerts_html"] and "Meal saved." in state["alerts_html"]
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert reverse("bell_state") in page and 'id="qa-list"' in page

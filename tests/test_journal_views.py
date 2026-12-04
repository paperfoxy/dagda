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
    assert response.url == entry.get_absolute_url()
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
    assert "<html" not in part and "bench" in part and "widget-meals" in part
    queue.complete(entry.jobs.get(), "Nothing to record.")
    assert "hx-get" not in logged_in.get(live).content.decode()


def test_questions_on_the_polled_dashboard_return_to_the_dashboard(logged_in, enqueue):
    entry = enqueue("bench")
    job = Job.objects.create(entry=entry, kind=Job.Kind.TASK, status=Job.Status.NEEDS_INPUT)
    Clarification.objects.create(job=job, question="How heavy?", tool_call_id="c1")
    part = logged_in.get(reverse("dashboard_live")).content.decode()
    assert 'name="next" value="/"' in part


def test_dashboard_lists_entries(logged_in, enqueue):
    enqueue("bench 3x8 at 60")
    response = logged_in.get(reverse("dashboard"))
    assert b"bench 3x8 at 60" in response.content


def test_run_worker_once(enqueue, settings, capsys):
    settings.DAGDA_LLM_CLIENT = "tests.llm_fakes.empty_plan"
    entry = enqueue("hello there")
    call_command("run_worker", "--once")
    assert "Processed 1 job(s)." in capsys.readouterr().out
    assert entry.jobs.get().result == "Nothing to record."
    assert llm_fakes  # imported for the dotted path

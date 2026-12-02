import pytest
from django.core.management import call_command
from django.urls import reverse

from journal.models import Entry, Job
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


def test_entry_page_refreshes_while_processing(logged_in):
    logged_in.post(reverse("dashboard"), {"text": "ran 5k"})
    entry = Entry.objects.get()
    response = logged_in.get(entry.get_absolute_url())
    assert b'http-equiv="refresh"' in response.content
    assert b"ran 5k" in response.content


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

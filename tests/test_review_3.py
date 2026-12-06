"""Fixes from code review 3 (6 Dec): login lockout on the admin, trusted proxy, safe
redirects, JSON 404s, worker restarts, alerts off the worker's main loop, settings saves."""

import threading
import time
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.core.management import call_command
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from agent import llm
from agent.llm import AssistantMessage, ScriptedLLM, ShuttingDown, call
from alerts.models import AlertPrefs, AlertSetting
from dagda.security import TrustedProxyMiddleware, client_ip
from devices.models import Device
from journal import queue, worker
from journal.models import Clarification, Job, Profile
from tests.test_runner import BENCH, drain, plan, task
from trackers.exercise.models import Set

pytestmark = pytest.mark.django_db


# --- S1: the admin login shares Dagda's lockout ---------------------------------------


def test_admin_login_goes_to_dagdas_login(client):
    response = client.get("/admin/login/?next=/admin/")
    assert response.status_code == 302
    assert response["Location"] == reverse("login") + "?next=%2Fadmin%2F"
    # A password posted straight at the admin's page is never checked there.
    response = client.post("/admin/login/", {"username": "ben", "password": "x"})
    assert response.status_code == 302 and response["Location"] == reverse("login")


def test_admin_still_works_after_dagdas_login(client, django_user_model):
    django_user_model.objects.create_superuser("boss", password="a-long-test-password")
    response = client.get("/admin/")
    assert response.status_code == 302  # to the login
    client.post(reverse("login"), {"username": "boss", "password": "a-long-test-password"})
    assert client.get("/admin/").status_code == 200


# --- S2: forwarded headers only from the proxy (esus) -------------------------------------


def _through(settings, **meta):
    seen = {}

    def view(request):
        seen["secure"] = request.is_secure()
        seen["ip"] = client_ip(request)

    TrustedProxyMiddleware(view)(RequestFactory().get("/", **meta))
    return seen


def test_forwarded_headers_count_only_from_the_proxy(settings):
    settings.BEHIND_PROXY = True
    settings.SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    settings.PROXY_IPS = ["10.0.0.5"]
    headers = {"HTTP_X_FORWARDED_PROTO": "https", "HTTP_X_FORWARDED_FOR": "1.2.3.4"}
    assert _through(settings, REMOTE_ADDR="10.0.0.5", **headers) == {
        "secure": True,
        "ip": "1.2.3.4",
    }
    # Straight to port 8000 from another machine: the claims are dropped.
    assert _through(settings, REMOTE_ADDR="10.0.0.9", **headers) == {
        "secure": False,
        "ip": "10.0.0.9",
    }


def test_no_proxy_list_trusts_everyone_as_before(settings):
    settings.BEHIND_PROXY = True
    settings.PROXY_IPS = []
    seen = _through(settings, REMOTE_ADDR="10.0.0.9", HTTP_X_FORWARDED_FOR="1.2.3.4")
    assert seen["ip"] == "1.2.3.4"


def test_settings_show_the_proxy_address(logged_in, settings):
    settings.PROXY_IPS = ["10.0.0.5"]
    assert "10.0.0.5" in logged_in.get(reverse("settings")).content.decode()


# --- S4: safe next= and JSON 404s --------------------------------------------------------


def test_answer_does_not_redirect_off_site(logged_in, enqueue):
    job = enqueue().jobs.get()
    question = Clarification.objects.create(job=job, question="How long?", tool_call_id="c")
    url = reverse("answer_question", args=[question.pk])
    response = logged_in.post(url, {"answer": "an hour", "next": "/\\evil.example"})
    assert response["Location"] == job.entry.get_absolute_url()


def test_api_unknown_entry_is_json(client):
    _device, token = Device.create_with_token("Phone")
    response = client.get("/api/entries/999", HTTP_AUTHORIZATION=f"Bearer {token}")
    assert response.status_code == 404
    assert response.json() == {"ok": False, "error": "No entry with that id from this device."}


# --- B3: a worker that stops puts its job back -------------------------------------------


@pytest.fixture
def shutdown():
    llm.SHUTDOWN.clear()
    yield llm.SHUTDOWN
    llm.SHUTDOWN.clear()


def test_stopping_mid_task_puts_the_job_back(enqueue, shutdown):
    entry = enqueue()
    worker.process_one(ScriptedLLM([plan(task(1, "Log bench"))]), "w")
    job = entry.jobs.get(kind="task")

    def stop_now(messages):
        raise ShuttingDown("The worker stopped while brigit was working.")

    worker.process_one(ScriptedLLM([stop_now]), "w")
    job.refresh_from_db()
    assert job.status == Job.Status.QUEUED and job.attempts == 0 and job.locked_until is None
    # The next worker carries on and finishes it.
    drain(ScriptedLLM([AssistantMessage(tool_calls=[call("log_workout", **BENCH)]), "Logged."]))
    job.refresh_from_db()
    assert job.status == Job.Status.DONE and Set.objects.count() == 3


def test_llamacpp_hangs_up_when_the_worker_stops(shutdown):
    shutdown.set()
    client = llm.LlamaCppClient("http://127.0.0.1:9/v1")
    with pytest.raises(ShuttingDown):
        client.chat([], [], thinking=False)


def test_jobs_left_by_a_dead_worker_on_this_machine_go_back(enqueue, now):
    enqueue()
    job = queue.claim_next("box:999999999", now)  # no such process
    assert queue.release_orphans("box:1234", now) == 1
    job.refresh_from_db()
    assert job.status == Job.Status.QUEUED and job.attempts == 0


def test_a_live_workers_job_is_left_alone(enqueue, now):
    import os

    enqueue()
    job = queue.claim_next(f"box:{os.getpid()}", now)
    assert queue.release_orphans("box:1", now) == 0
    job.refresh_from_db()
    assert job.status == Job.Status.RUNNING


# --- B5: a Stop pressed as the task finishes still stops it -------------------------------


def test_stop_in_the_moment_before_the_save_wins(enqueue, monkeypatch):
    entry = enqueue()
    worker.process_one(ScriptedLLM([plan(task(1, "Log bench"))]), "w")
    job = entry.jobs.get(kind="task")
    real_complete = queue.complete

    def pressed_just_now(job, result, now=None):
        Job.objects.filter(pk=job.pk).update(cancelled_at=timezone.now())
        real_complete(job, result, now)

    monkeypatch.setattr(queue, "complete", pressed_just_now)
    drain(ScriptedLLM([AssistantMessage(tool_calls=[call("log_workout", **BENCH)]), "Logged."]))
    job.refresh_from_db()
    assert job.status == Job.Status.CANCELLED and job.cancelled_at is not None
    assert not Set.objects.exists()


# --- B1: alerts on their own thread, and a timer when the worker is down -----------------


def test_alerts_run_while_the_worker_is_busy(db, monkeypatch):
    ticks = []
    monkeypatch.setattr(worker.alerts, "tick", lambda: ticks.append(time.time()))
    stop = threading.Event()
    busy = threading.Event()

    class SlowClient:
        def chat(self, *a, **k):
            busy.set()
            stop.wait(2)
            raise AssertionError("not reached")

    # The alert thread ticks at start and every 0.05 s even with nothing queued.
    thread = threading.Thread(
        target=worker.run_forever,
        args=(stop,),
        kwargs={"client": SlowClient(), "poll_seconds": 0.01, "stale_check_seconds": 0.05},
    )
    thread.start()
    time.sleep(0.3)
    stop.set()
    thread.join(5)
    assert len(ticks) >= 3
    assert cache.get(worker.ALERTS_SEEN_KEY) is not None


def test_alerts_tick_command_waits_for_a_running_worker(db, monkeypatch):
    ticks = []
    monkeypatch.setattr(worker.alerts, "tick", lambda: ticks.append(1))
    cache.set(worker.ALERTS_SEEN_KEY, time.time())
    call_command("alerts_tick", if_worker_down=5)
    assert ticks == []
    cache.set(worker.ALERTS_SEEN_KEY, time.time() - 600)
    call_command("alerts_tick", if_worker_down=5)
    assert ticks == [1]


# --- B6: settings save all or nothing ----------------------------------------------------


def _settings_post(**extra):
    data = {
        "theme": "",
        "al_present": "1",
        "al_quiet_start": "22:00",
        "al_quiet_end": "07:00",
        "al_daily_cap": "",
        "al_push_on": "on",
        "al_dagda__question": "on",
        "al_dagda__question__minutes": "2",
    }
    data.update(extra)
    return data


def test_a_bad_alert_number_saves_nothing(logged_in, user):
    logged_in.post(
        reverse("settings"),
        _settings_post(al_dagda__question__minutes="999", body_weight_kg="90"),
    )
    assert not AlertSetting.objects.exists()
    assert Profile.objects.get(user=user).body_weight_kg is None


def test_a_bad_profile_field_saves_no_alerts(logged_in):
    logged_in.post(reverse("settings"), _settings_post(al_daily_cap="5", body_weight_kg="abc"))
    assert AlertPrefs.load().daily_cap is None
    assert not AlertSetting.objects.exists()


def test_good_settings_save_both(logged_in, user):
    logged_in.post(reverse("settings"), _settings_post(al_daily_cap="5", body_weight_kg="90"))
    assert AlertPrefs.load().daily_cap == 5
    assert AlertSetting.objects.filter(key="dagda.question", enabled=True).exists()
    assert Profile.objects.get(user=user).body_weight_kg == 90


def test_stuck_waits_from_back_in_queue_not_from_made(enqueue, now):
    from alerts import core

    enqueue()
    Job.objects.update(created_at=now - timedelta(hours=2))
    assert core._stuck(now, {"minutes": 30}) == []

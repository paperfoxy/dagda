"""Phase 5: alert types, ntfy pushes, quiet hours and the daily cap."""

from datetime import time, timedelta
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import AlertEvent
from alerts import service
from alerts.models import AlertPrefs, AlertSetting, PushLog
from dagda import days
from journal.models import Alert, Clarification, Job


@pytest.fixture
def ntfy(settings):
    settings.NTFY_URL = "https://ntfy.example.org"
    settings.NTFY_TOPIC = "dagda"
    settings.PUBLIC_URL = "https://dagda.example.org"
    with mock.patch("alerts.service.requests.post") as post:
        post.return_value.status_code = 200
        yield post


def _at(hour, minute=0):
    # A clock time within the current Dagda day (5am to 5am), so pushes sent "now" count
    # towards the same day even when the suite runs between midnight and 5am.
    return days.at_on(days.today(), time(hour, minute))


def _question(enqueue, minutes_ago=10):
    entry = enqueue("porridge")
    job = Job.objects.create(entry=entry, kind=Job.Kind.TASK, tracker="meals", status="needs_input")
    q = Clarification.objects.create(job=job, question="How much oats?", tool_call_id="c1")
    Clarification.objects.filter(pk=q.pk).update(
        created_at=timezone.now() - timedelta(minutes=minutes_ago)
    )
    return q


def test_question_waiting_is_declared_and_on(db):
    keys = [d.key for d in service.declared()]
    assert "dagda.question" in keys
    assert service.setting(service.find("dagda.question"))[0] is True


def test_a_waiting_question_is_pushed_once(ntfy, enqueue):
    _question(enqueue)
    service.tick(timezone.now())
    service.tick(timezone.now() + timedelta(minutes=5))
    assert ntfy.call_count == 1
    payload = ntfy.call_args.kwargs["json"]
    assert payload["topic"] == "dagda" and "How much oats?" in payload["message"]
    assert payload["click"].startswith("https://dagda.example.org/entries/")
    assert Alert.objects.get(kind="dagda.question").push == Alert.Push.SENT


def test_a_fresh_question_waits(ntfy, enqueue):
    _question(enqueue, minutes_ago=0)
    service.tick(timezone.now())
    assert ntfy.call_count == 0


def test_switched_off_type_sends_nothing(ntfy, enqueue):
    AlertSetting.objects.create(key="dagda.question", enabled=False, params={})
    _question(enqueue)
    service.tick(_at(12))
    assert ntfy.call_count == 0 and not Alert.objects.exists()


def test_quiet_hours_hold_then_send_one_digest(ntfy, db):
    prefs = AlertPrefs.load()
    prefs.quiet_on, prefs.quiet_start, prefs.quiet_end = True, time(22), time(7)
    prefs.save()
    service.notify("dagda.question", AlertEvent("one", dedupe="1"))
    service.notify("dagda.question", AlertEvent("two", dedupe="2"))
    service.deliver(_at(23))
    assert ntfy.call_count == 0
    assert Alert.objects.filter(push=Alert.Push.HELD).count() == 2
    service.deliver(_at(7, 1))
    assert ntfy.call_count == 1
    assert "2 alerts" in ntfy.call_args.kwargs["json"]["title"]


def test_no_quiet_hours_by_default(db):
    assert AlertPrefs.load().is_quiet(time(3)) is False


def test_daily_cap(ntfy, db):
    prefs = AlertPrefs.load()
    prefs.daily_cap = 1
    prefs.save()
    service.notify("dagda.question", AlertEvent("one", dedupe="1"))
    service.notify("dagda.question", AlertEvent("two", dedupe="2"))
    service.deliver(_at(12))
    assert ntfy.call_count == 1
    assert Alert.objects.filter(push=Alert.Push.CAPPED).count() == 1


def test_failed_push_is_logged(ntfy, db):
    ntfy.return_value.status_code = 403
    service.notify("dagda.question", AlertEvent("one", dedupe="1"))
    service.deliver(_at(12))
    assert Alert.objects.get().push == Alert.Push.FAILED
    assert PushLog.objects.get().ok is False


def test_without_ntfy_alerts_stay_in_app(db, settings):
    settings.NTFY_URL = ""
    alert = service.notify("dagda.question", AlertEvent("one"))
    assert alert.push == ""


def test_settings_save_alerts(logged_in, db):
    response = logged_in.post(
        reverse("settings_section", args=["alerts"]),
        {
            "theme": "cassette",
            "al_present": "1",
            "al_push_on": "on",
            "al_quiet_on": "on",
            "al_quiet_start": "23:00",
            "al_quiet_end": "06:30",
            "al_daily_cap": "4",
            "al_dagda__question__minutes": "5",
        },
    )
    assert response.status_code == 302
    prefs = AlertPrefs.load()
    assert prefs.quiet_on and prefs.quiet_start == time(23) and prefs.daily_cap == 4
    row = AlertSetting.objects.get(key="dagda.question")
    assert row.enabled is False and row.params == {"minutes": 5}


def test_settings_bad_cap_is_refused(logged_in, db):
    response = logged_in.post(
        reverse("settings_section", args=["alerts"]),
        {
            "al_present": "1",
            "al_quiet_start": "22:00",
            "al_quiet_end": "07:00",
            "al_daily_cap": "0",
        },
    )
    assert response.status_code == 200
    assert "daily cap" in response.content.decode()


def test_send_test(logged_in, ntfy):
    logged_in.post(reverse("alerts_test"))
    assert ntfy.call_count == 1 and PushLog.objects.get().test is True


def test_other_types_exist_and_start_off(db):
    for key in (
        "dagda.task_failed",
        "dagda.brigit_down",
        "dagda.stuck",
        "exercise.no_workout",
        "meals.nothing_logged",
    ):
        d = service.find(key)
        assert d is not None and service.setting(d)[0] is False, key


def _turn_on(key, **params):
    AlertSetting.objects.create(key=key, enabled=True, params=params)


def test_failed_task_pushes_only_when_switched_on(ntfy, enqueue):
    from journal import queue

    job = enqueue("x").jobs.get()
    queue.fail(job, "boom")
    assert Alert.objects.get().push == ""  # still in the bell
    _turn_on("dagda.task_failed")
    queue.fail(enqueue("y").jobs.get(), "boom")
    service.deliver(_at(12))
    assert ntfy.call_count == 1


def test_brigit_down_after_the_set_minutes(ntfy, db):
    from alerts import core

    _turn_on("dagda.brigit_down", minutes=15)
    began = timezone.now()
    core.llm_failed(began)
    service.tick(began + timedelta(minutes=5))
    assert ntfy.call_count == 0
    service.tick(began + timedelta(minutes=16))
    service.tick(began + timedelta(minutes=20))
    assert ntfy.call_count == 1
    core.llm_ok()
    assert core._brigit_down(began + timedelta(hours=1), {"minutes": 15}) == []


def test_stuck_entries(ntfy, enqueue):
    from journal.models import Job

    _turn_on("dagda.stuck", minutes=30)
    enqueue("x")
    Job.objects.update(updated_at=timezone.now() - timedelta(minutes=45))
    service.tick(timezone.now())
    assert ntfy.call_count == 1 and "worker" in ntfy.call_args.kwargs["json"]["message"]


def test_old_task_just_back_in_the_queue_is_not_stuck(ntfy, enqueue):
    """Review 3: a task made long ago but answered, unblocked or restarted a moment ago
    has only just started waiting."""
    from journal.models import Job

    _turn_on("dagda.stuck", minutes=30)
    enqueue("x")
    Job.objects.update(created_at=timezone.now() - timedelta(hours=3))  # updated_at: now
    service.tick(timezone.now())
    assert ntfy.call_count == 0
    # A retry whose time came round 45 minutes ago has waited 45 minutes.
    Job.objects.update(
        updated_at=timezone.now() - timedelta(hours=1),
        available_at=timezone.now() - timedelta(minutes=45),
    )
    service.tick(timezone.now())
    assert ntfy.call_count == 1


def test_no_workout_nudge(ntfy, db):
    from trackers.exercise.models import Workout

    _turn_on("exercise.no_workout", days=4, hour=17)
    Workout.objects.create(started_at=timezone.now() - timedelta(days=6))
    service.tick(_at(9))
    assert ntfy.call_count == 0  # before 17:00
    service.tick(_at(18))
    service.tick(_at(19))
    assert ntfy.call_count == 1  # once a day


def test_nothing_logged_reminder(ntfy, db):
    _turn_on("meals.nothing_logged", hour=20)
    service.tick(_at(21))
    assert ntfy.call_count == 1


def test_question_push_stays_out_of_the_alerts_tab(ntfy, enqueue, logged_in):
    """Ben: a question showed twice in the bell, as a question and as an alert."""
    _question(enqueue)
    service.tick(timezone.now())
    assert ntfy.call_count == 1
    assert Alert.objects.get(kind="dagda.question").in_bell is False
    state = logged_in.get(reverse("bell_state")).json()
    assert state["alerts"] == 0 and "How much oats?" not in state["alerts_html"]
    assert len(state["questions"]) == 1

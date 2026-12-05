from datetime import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from agent.contract import ToolContext
from journal.models import Entry, Profile
from trackers.activity import calories, services
from trackers.activity.models import Activity
from trackers.activity.tracker import ActivityTracker

pytestmark = pytest.mark.django_db

NOW = datetime(2026, 12, 5, 17, 0)


def _ctx(text="walked 45 minutes, 3.2 km"):
    entry = Entry.objects.create(text=text)
    Entry.objects.filter(pk=entry.pk).update(created_at=timezone.make_aware(NOW))
    entry.refresh_from_db()
    return ToolContext(now=timezone.make_aware(NOW), entry=entry)


def _run(name, ctx=None, **arguments):
    tool = next(t for t in ActivityTracker().tools() if t.name == name)
    return tool.handler(ctx or _ctx(), tool.args.model_validate(arguments))


def test_start_is_worked_back_from_when_it_was_typed():
    result = _run("log_activity", kind="Walk", duration_minutes=45, distance_km=3.2)
    assert result.ok, result.message
    a = Activity.objects.get()
    assert a.kind == "walk"
    assert timezone.localtime(a.started_at).strftime("%H:%M") == "16:15"
    assert a.duration_s == 45 * 60 and a.distance_m == 3200
    assert a.pace == "14:04 /km"


def test_a_given_start_time_wins():
    _run("log_activity", kind="hike", duration_minutes=120, start_time="10:30", date="today")
    assert timezone.localtime(Activity.objects.get().started_at).strftime("%H:%M") == "10:30"


def test_no_numbers_means_ask_first():
    result = _run("log_activity", _ctx("went for a walk"), kind="walk", duration_minutes=30)
    assert not result.ok and "ask_user" in result.message
    assert not Activity.objects.exists()


def test_effort_must_be_a_known_word():
    with pytest.raises(ValueError):
        _run("log_activity", kind="run", duration_minutes=30, effort="brutal")


def test_find_update_delete_and_undo():
    ctx = _ctx()
    _run("log_activity", ctx, kind="bike ride", duration_minutes=60, distance_km=20)
    found = _run("find_activities", kind="ride")
    a = Activity.objects.get()
    assert f"[id {a.pk}]" in found.data["activities"][0]
    assert a.pace == "20.0 km/h"
    _run("update_activity", activity_id=a.pk, distance_km=0, effort="hard")
    a.refresh_from_db()
    assert a.distance_m is None and a.effort == "hard"
    assert ActivityTracker().entry_records(ctx.entry)[0].url == a.get_absolute_url()
    assert services.undo_entry(ctx.entry) == 1
    assert not Activity.objects.exists()


def test_kcal_uses_speed_then_effort():
    walk = Activity(kind="walk", duration_s=3600, distance_m=4800)
    assert round(calories.kcal(walk, 80)) == round(3.5 * 80)
    football = Activity(kind="bubble football", duration_s=3600, effort="hard")
    assert round(calories.kcal(football, 80)) == round(7.0 * 1.25 * 80)
    assert calories.kcal(Activity(kind="climbing", duration_s=3600), None) is None


def test_routing_keeps_gym_and_out_and_about_apart():
    from trackers.exercise.tracker import ExerciseTracker

    assert "gym" in ExerciseTracker().description.lower()
    assert "never weights" in ActivityTracker().description.lower()


def test_pages(logged_in, user):
    Profile.objects.update_or_create(user=user, defaults={"body_weight_kg": 80})
    a = Activity.objects.create(
        kind="hike", started_at=timezone.now(), duration_s=7200, distance_m=9000
    )
    assert "Hike" in logged_in.get(reverse("activity:activity_list")).content.decode()
    page = logged_in.get(a.get_absolute_url()).content.decode()
    assert "Change this activity" in page and "kcal" in page
    edit = reverse("activity:activity_edit", args=[a.pk])
    response = logged_in.post(
        edit,
        {
            "kind": "Hill walk",
            "date": "2026-12-05",
            "time": "09:00",
            "duration_minutes": 90,
            "distance_km": "7.5",
            "effort": "moderate",
            "notes": "",
        },
    )
    assert response.status_code == 302
    a.refresh_from_db()
    assert a.kind == "hill walk" and a.duration_s == 5400 and a.distance_m == 7500
    logged_in.post(reverse("activity:activity_delete", args=[a.pk]))
    assert not Activity.objects.exists()

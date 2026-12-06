"""Phase 6: watch exercise sessions from Health Connect: walks to Out and about, gym
sessions joined to the workout logged then, or a bare one brigit asks about."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from django.utils.dateparse import parse_datetime

from devices.models import Device
from journal.models import Entry
from trackers.activity.models import Activity
from trackers.exercise import services as gym
from trackers.exercise.models import WatchSession, Workout
from trackers.exercise.services import SetData
from trackers.exercise.watch import ask_unexplained


@pytest.fixture
def token(db, user, settings):
    settings.TIME_ZONE = "UTC"
    _d, token = Device.create_with_token("Phone", allow_entries=False, allow_health=True)
    return token


def _send(client, token, sessions=None, deleted=None):
    body = {"timestamp": "2026-12-05T20:00:00Z"}
    if sessions:
        body["exercise"] = sessions
    if deleted:
        body["deleted"] = deleted
    return client.post(
        "/api/health",
        data=json.dumps(body),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )


def _session(rid, code, start, end, **extra):
    return {
        "type": str(code),
        "start_time": start,
        "end_time": end,
        "duration_seconds": int((parse_datetime(end) - parse_datetime(start)).total_seconds()),
        "metadata": {"id": rid},
        **extra,
    }


WALK = _session(
    "walk-1", 79, "2026-12-05T10:00:00Z", "2026-12-05T10:45:00Z", distance_meters=3600.4
)
BIKE = _session(
    "bike-1",
    9,
    "2026-12-05T14:00:00Z",
    "2026-12-05T14:25:00Z",
    avg_heart_rate_bpm=128,
    max_heart_rate_bpm=151,
)
WEIGHTS = _session("lift-1", 81, "2026-12-05T14:30:00Z", "2026-12-05T15:20:00Z")


def test_a_walk_goes_to_out_and_about(client, token):
    r = _send(client, token, [WALK])
    assert r.json()["saved"] == {"exercise": 1}
    a = Activity.objects.get()
    assert (a.kind, a.minutes, a.distance_m, a.source) == ("walk", 45, 3600, "device")
    _send(client, token, [WALK])
    assert Activity.objects.count() == 1 and not WatchSession.objects.exists()


def test_the_watch_takes_over_a_typed_walk(client, token):
    typed = Activity.objects.create(
        kind="walk",
        started_at=parse_datetime("2026-12-05T10:20:00Z"),
        duration_s=1800,
        distance_m=2500,
        distance_estimated=True,
    )
    _send(client, token, [WALK])
    typed.refresh_from_db()
    assert Activity.objects.count() == 1
    assert (typed.minutes, typed.distance_m, typed.distance_estimated) == (45, 3600, False)
    assert typed.source == "typed"  # still undone with its entry
    _send(client, token, deleted=[{"type": "exercise", "id": "walk-1"}])
    assert Activity.objects.get().external_key is None


def test_a_gym_session_joins_the_workout_logged_then(client, token):
    workout, _ = gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Squat (Barbell)", [SetData(reps=5, weight_kg=100)])],
        start_time=datetime(2026, 12, 5, 14, 10).time(),
    )
    _send(client, token, [BIKE, WEIGHTS])
    assert Workout.objects.count() == 1
    assert set(workout.watch_sessions.values_list("kind", flat=True)) == {
        "stationary bike",
        "weights",
    }
    s = WatchSession.objects.get(kind="stationary bike")
    assert s.minutes == 25
    assert not Activity.objects.exists()


def test_with_no_workout_a_bare_one_is_made_and_brigit_asks_later(client, token):
    _send(client, token, [BIKE, WEIGHTS])
    bare = Workout.objects.get()
    assert bare.name == "From watch: stationary bike"
    assert bare.duration_seconds == 80 * 60  # 14:00 to 15:20, both sessions
    ended = parse_datetime(WEIGHTS["end_time"])
    assert ask_unexplained(ended + timedelta(hours=4)) == 0  # waits for a Strong import
    morning = datetime(2026, 12, 6, 9, 0, tzinfo=ended.tzinfo)
    assert ask_unexplained(morning - timedelta(minutes=1)) == 0
    assert ask_unexplained(morning) == 1
    entry = Entry.objects.get()
    assert entry.source == "watch"
    assert "stationary bike and weights, from 14:00 to 15:20 (80 min)" in entry.text
    assert "date 2026-12-05 and start_time 14:00" in entry.text
    assert entry.jobs.filter(kind="analyse").exists()
    assert ask_unexplained(morning + timedelta(hours=1)) == 0  # asked once


def test_a_workout_typed_afterwards_fills_the_bare_one(client, token):
    _send(client, token, [WEIGHTS])
    gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Leg Press", [SetData(reps=10, weight_kg=120)])],
        start_time=datetime(2026, 12, 5, 14, 30).time(),
    )
    assert Workout.objects.count() == 1
    assert ask_unexplained(datetime(2026, 12, 6, 10, 0, tzinfo=UTC)) == 0
    assert not Entry.objects.exists()


def test_a_deleted_session_takes_its_empty_bare_workout(client, token):
    _send(client, token, [BIKE])
    _send(client, token, deleted=[{"type": "exercise", "id": "bike-1"}])
    assert not Workout.objects.exists() and not WatchSession.objects.exists()


def test_the_worker_tick_runs_tracker_upkeep(client, token, monkeypatch):
    from journal import worker

    _send(client, token, [BIKE])
    later = datetime(2026, 12, 6, 9, 30, tzinfo=UTC)  # the morning after
    monkeypatch.setattr(worker.timezone, "now", lambda: later)
    worker.alerts_tick()
    assert Entry.objects.filter(source="watch").count() == 1


RIDE = _session("ride-1", 8, "2026-12-05T13:20:00Z", "2026-12-05T13:55:00Z", distance_meters=9000)


def test_a_bike_ride_inside_a_gym_workout_is_the_gyms(client, token):
    workout, _ = gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Bench Press", [SetData(reps=5, weight_kg=80)])],
        start_time=datetime(2026, 12, 5, 13, 15).time(),
        duration_seconds=75 * 60,
    )
    _send(client, token, [RIDE, WALK])
    assert list(Activity.objects.values_list("kind", flat=True)) == ["walk"]
    s = WatchSession.objects.get()
    assert (s.kind, s.workout) == ("indoor bike ride", workout)


def test_a_ride_right_after_the_watch_gym_session_joins_it(client, token):
    after = _session("ride-2", 8, "2026-12-05T15:25:00Z", "2026-12-05T15:50:00Z")
    _send(client, token, [BIKE, WEIGHTS, after])
    assert not Activity.objects.exists()
    assert Workout.objects.count() == 1 and WatchSession.objects.count() == 3


def test_migration_moves_rides_already_filed(client, token):
    import importlib

    from django.apps import apps

    workout, _ = gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Bench Press", [SetData(reps=5, weight_kg=80)])],
        start_time=datetime(2026, 12, 5, 13, 15).time(),
    )
    Activity.objects.create(
        kind="bike ride",
        started_at=parse_datetime(RIDE["start_time"]),
        duration_s=35 * 60,
        source="device",
        external_key="hc:ride-1",
    )
    importlib.import_module("trackers.exercise.migrations.0006_move_indoor_rides").move(apps, None)
    assert not Activity.objects.exists()
    assert WatchSession.objects.get().workout == workout


def test_a_walk_next_to_a_gym_workout_stays_out(client, token):
    workout, _ = gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Bench Press", [SetData(reps=5, weight_kg=80)])],
        start_time=datetime(2026, 12, 5, 10, 30).time(),
        duration_seconds=60 * 60,
    )
    _send(client, token, [WALK])
    assert list(Activity.objects.values_list("kind", flat=True)) == ["walk"]
    assert not WatchSession.objects.exists()
    assert workout.watch_sessions.count() == 0


def test_migration_gives_walks_back(client, token):
    import importlib

    from django.apps import apps

    workout, _ = gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Bench Press", [SetData(reps=5, weight_kg=80)])],
        start_time=datetime(2026, 12, 5, 10, 30).time(),
    )
    WatchSession.objects.create(
        external_key="hc:walk-1",
        kind="indoor walk",
        started_at=parse_datetime(WALK["start_time"]),
        ended_at=parse_datetime(WALK["end_time"]),
        distance_m=3600.4,
        workout=workout,
    )
    bare = Workout.objects.create(
        name="From watch: walk", started_at=parse_datetime(WALK["start_time"])
    )
    WatchSession.objects.create(
        external_key="hc:walk-2",
        kind="walk",
        started_at=parse_datetime(WALK["start_time"]),
        ended_at=parse_datetime(WALK["end_time"]),
        workout=bare,
    )
    importlib.import_module("trackers.exercise.migrations.0007_walks_back_out").give_back(
        apps, None
    )
    assert not WatchSession.objects.exists()
    walk = Activity.objects.get(external_key="hc:walk-1")
    assert (walk.kind, walk.minutes, walk.distance_m, walk.source) == ("walk", 45, 3600, "device")
    assert Activity.objects.count() == 2
    assert list(Workout.objects.all()) == [workout]


def test_strongs_copy_of_a_workout_is_skipped(client, token):
    strong = _session("strong-1", 81, "2026-12-05T13:55:00Z", "2026-12-05T15:20:00Z")
    strong["metadata"]["data_origin"] = "io.strongapp.strong"
    watch = dict(WEIGHTS, metadata={"id": "lift-1", "data_origin": "com.sec.android.app.shealth"})
    _send(client, token, [BIKE, watch, strong])
    assert WatchSession.objects.count() == 2
    assert WatchSession.objects.get(kind="weights").origin == "com.sec.android.app.shealth"
    assert not Activity.objects.exists()


def test_migration_drops_a_session_lying_over_the_others(client, token):
    import importlib

    from django.apps import apps

    _send(client, token, [BIKE, WEIGHTS])
    workout = Workout.objects.get()
    WatchSession.objects.create(
        external_key="hc:strong-1",
        kind="weights",
        started_at=parse_datetime("2026-12-05T13:58:00Z"),
        ended_at=parse_datetime("2026-12-05T15:20:00Z"),
        workout=workout,
    )
    importlib.import_module("trackers.exercise.migrations.0009_strong_sessions").drop_covering(
        apps, None
    )
    assert set(WatchSession.objects.values_list("external_key", flat=True)) == {
        "hc:bike-1",
        "hc:lift-1",
    }


def test_a_ride_before_the_weights_in_one_sync_is_the_gyms(client, token):
    """Review 4 B1: the ride came first in the payload, so Gym skipped it (no workout
    yet) and Out and about then skipped it too (it lay on the new bare workout)."""
    ride = _session("r1", 8, "2026-12-05T14:00:00Z", "2026-12-05T14:25:00Z")
    _send(client, token, [ride, WEIGHTS])
    assert set(WatchSession.objects.values_list("kind", flat=True)) == {
        "indoor bike ride",
        "weights",
    }
    assert Workout.objects.count() == 1 and not Activity.objects.exists()


def test_an_other_workout_away_from_the_gym_is_out_and_about(client, token):
    _send(client, token, [_session("o1", 0, "2026-12-05T10:00:00Z", "2026-12-05T10:40:00Z")])
    assert not Workout.objects.exists()
    assert Activity.objects.get().kind == "workout"


def test_a_strong_import_takes_over_the_bare_workout(client, token):
    from trackers.exercise.strong import import_strong

    _send(client, token, [BIKE, WEIGHTS])
    csv_text = (
        "Date,Workout Name,Duration,Exercise Name,Set Order,Weight,Reps,Distance,Seconds,"
        "Notes,Workout Notes,RPE\n"
        "2026-12-05 14:05:00,Legs,1h 10m,Leg Press,1,120,10,,,,,\n"
    )
    import_strong(csv_text)
    w = Workout.objects.get()
    assert w.source == "strong" and w.watch_sessions.count() == 2


def test_a_watch_entry_is_not_numbers_typed(db):
    """Review 4 B2: the times in Dagda's own question switched the Gym guard off."""
    from django.utils import timezone

    from agent.amounts import gave_numbers
    from agent.contract import ToolContext

    e = Entry.objects.create(text="My watch recorded a gym session ... (60 min).", source="watch")
    assert not gave_numbers(ToolContext(now=timezone.now(), entry=e))

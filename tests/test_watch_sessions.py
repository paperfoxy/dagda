"""Watch exercise sessions from Health Connect (Ben, 6 Dec): the watch never makes a Gym
workout. Every session lands in Out and about, and moves onto a Gym workout (typed or
from Strong) when its time fits one. An "other workout" joins a Gym workout it fits (Ben, 7 Dec:
his weight machines), else Out and about asks what it was."""

import json
from datetime import UTC, datetime

import pytest
from django.utils.dateparse import parse_datetime

from devices.models import Device
from journal.models import Entry
from trackers.activity.models import Activity
from trackers.exercise import services as gym
from trackers.exercise.models import WatchSession, Workout
from trackers.exercise.services import SetData


@pytest.fixture
def token(db, user, settings, monkeypatch):
    settings.TIME_ZONE = "UTC"
    # The sessions below are on 5 Dec; "other workouts" older than 3 days aren't asked about.
    monkeypatch.setattr(
        "django.utils.timezone.now", lambda: datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
    )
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


def test_with_no_workout_gym_sessions_stay_out_and_about(client, token):
    _send(client, token, [BIKE, WEIGHTS])
    assert not Workout.objects.exists() and not WatchSession.objects.exists()
    assert set(Activity.objects.values_list("kind", flat=True)) == {"stationary bike", "weights"}
    assert not Entry.objects.exists()  # nothing to ask about


def test_a_workout_typed_afterwards_pulls_them_out_of_out_and_about(client, token):
    _send(client, token, [BIKE, WEIGHTS, WALK])
    workout, _ = gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Leg Press", [SetData(reps=10, weight_kg=120)])],
        start_time=datetime(2026, 12, 5, 14, 30).time(),
    )
    assert set(workout.watch_sessions.values_list("kind", flat=True)) == {
        "stationary bike",
        "weights",
    }
    assert list(Activity.objects.values_list("kind", flat=True)) == ["walk"]
    _send(client, token, [BIKE, WEIGHTS])  # a later sync leaves them on the workout
    assert workout.watch_sessions.count() == 2 and Activity.objects.count() == 1


def test_deleting_the_workout_gives_them_back(client, token):
    workout, _ = gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Leg Press", [SetData(reps=10, weight_kg=120)])],
        start_time=datetime(2026, 12, 5, 14, 30).time(),
    )
    _send(client, token, [BIKE, WEIGHTS])
    assert workout.watch_sessions.count() == 2
    workout.delete()
    assert not WatchSession.objects.exists()
    bike = Activity.objects.get(external_key="hc:bike-1")
    assert (bike.kind, bike.minutes, bike.source) == ("stationary bike", 25, "device")


def test_a_deleted_session_goes(client, token):
    _send(client, token, [BIKE])
    _send(client, token, deleted=[{"type": "exercise", "id": "bike-1"}])
    assert not Activity.objects.exists() and not WatchSession.objects.exists()


def test_merging_workouts_keeps_watch_sessions(client, token):
    day = datetime(2026, 12, 5).date()
    a, _ = gym.log_workout(
        day=day,
        exercises=[("Leg Press", [SetData(reps=10, weight_kg=120)])],
        start_time=datetime(2026, 12, 5, 14, 0).time(),
    )
    b, _ = gym.log_workout(
        day=day,
        exercises=[("Squat", [SetData(reps=5, weight_kg=100)])],
        start_time=datetime(2026, 12, 5, 14, 40).time(),
        new_session=True,
    )
    _send(client, token, [BIKE, WEIGHTS])
    gym.merge_workouts([a, b])
    assert WatchSession.objects.filter(workout=a).count() == 2
    assert not Activity.objects.exists()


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
    gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Leg Press", [SetData(reps=10, weight_kg=120)])],
        start_time=datetime(2026, 12, 5, 14, 30).time(),
    )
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
    gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Leg Press", [SetData(reps=10, weight_kg=120)])],
        start_time=datetime(2026, 12, 5, 14, 30).time(),
    )
    _send(client, token, [BIKE, watch, strong])
    assert WatchSession.objects.count() == 2
    assert WatchSession.objects.get(kind="weights").origin == "com.sec.android.app.shealth"
    assert not Activity.objects.exists()


def test_migration_drops_a_session_lying_over_the_others(client, token):
    import importlib

    from django.apps import apps

    workout, _ = gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Leg Press", [SetData(reps=10, weight_kg=120)])],
        start_time=datetime(2026, 12, 5, 14, 30).time(),
    )
    _send(client, token, [BIKE, WEIGHTS])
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


def test_a_ride_before_the_weights_is_the_gyms_once_a_workout_is_logged(client, token):
    """Review 4 B1, now: with no workout both stay out; Strong's import pulls both in."""
    from trackers.exercise.strong import import_strong

    ride = _session("r1", 8, "2026-12-05T14:00:00Z", "2026-12-05T14:25:00Z")
    _send(client, token, [ride, WEIGHTS])
    assert Activity.objects.count() == 2 and not Workout.objects.exists()
    import_strong(
        "Date,Workout Name,Duration,Exercise Name,Set Order,Weight,Reps,Distance,Seconds,"
        "Notes,Workout Notes,RPE\n"
        "2026-12-05 14:30:00,Legs,50m,Leg Press,1,120,10,,,,,\n"
    )
    assert set(WatchSession.objects.values_list("kind", flat=True)) == {
        "indoor bike ride",
        "weights",
    }
    assert Workout.objects.count() == 1 and not Activity.objects.exists()


def test_an_other_workout_during_a_gym_workout_joins_it(client, token):
    """Ben, 7 Dec (was: never imported): his weight machines come through this way."""
    gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Leg Press", [SetData(reps=10, weight_kg=120)])],
        start_time=datetime(2026, 12, 5, 10, 0).time(),
    )
    _send(client, token, [_session("o1", 0, "2026-12-05T10:00:00Z", "2026-12-05T10:40:00Z")])
    assert not Activity.objects.exists() and WatchSession.objects.get().kind == "weights"


def test_migration_undoes_bare_watch_workouts(client, token):
    import importlib

    from django.apps import apps

    start, end = parse_datetime(BIKE["start_time"]), parse_datetime(BIKE["end_time"])
    bare = Workout.objects.create(name="From watch: stationary bike", started_at=start)
    WatchSession.objects.create(
        external_key="hc:bike-1",
        kind="stationary bike",
        started_at=start,
        ended_at=end,
        workout=bare,
    )
    answered, _ = gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Squat", [SetData(reps=5, weight_kg=100)])],
        start_time=datetime(2026, 12, 5, 18, 0).time(),
    )
    answered.name = "From watch: weights"
    answered.save()
    WatchSession.objects.create(
        external_key="hc:o1", kind="workout", started_at=start, ended_at=end, workout=answered
    )
    Activity.objects.create(kind="workout", started_at=start, source="device", external_key="hc:o2")
    importlib.import_module(
        "trackers.exercise.migrations.0010_watch_never_makes_workouts"
    ).forwards(apps, None)
    assert list(Workout.objects.all()) == [answered]
    assert not WatchSession.objects.exists()
    bike = Activity.objects.get()
    assert (bike.kind, bike.minutes, bike.external_key) == ("stationary bike", 25, "hc:bike-1")


def test_a_strong_import_pulls_in_the_watch_sessions(client, token):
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
    assert not Activity.objects.exists()


def test_a_watch_entry_is_not_numbers_typed(db):
    """Review 4 B2: the times in Dagda's own question switched the Gym guard off."""
    from django.utils import timezone

    from agent.amounts import gave_numbers
    from agent.contract import ToolContext

    e = Entry.objects.create(text="My watch recorded a gym session ... (60 min).", source="watch")
    assert not gave_numbers(ToolContext(now=timezone.now(), entry=e))


# -- Ben, 6 Dec (2): walks the watch broke up, "other workout" questions, periodic pass --

PIECES = [
    _session("p1", 79, "2026-12-05T10:00:00Z", "2026-12-05T10:20:00Z", distance_meters=1500),
    _session("p2", 79, "2026-12-05T10:40:00Z", "2026-12-05T11:00:00Z", distance_meters=1600),
    _session("p3", 79, "2026-12-05T11:20:00Z", "2026-12-05T11:40:00Z", distance_meters=1400),
]


def test_a_walk_broken_into_pieces_is_one_walk(client, token, logged_in):
    from trackers.activity.models import ActivityPart

    _send(client, token, [PIECES[2], PIECES[0], PIECES[1]])
    walk = Activity.objects.get()
    assert walk.started_at == parse_datetime("2026-12-05T10:00:00Z")
    assert (walk.minutes, walk.distance_m) == (60, 4500)  # moving time
    assert ActivityPart.objects.filter(activity=walk).count() == 3
    page = logged_in.get(walk.get_absolute_url()).content.decode()
    assert page.count("is-rest") >= 2 and "60 min moving" in page
    _send(client, token, [PIECES[1]])  # a resend changes nothing
    assert Activity.objects.count() == 1 and walk.parts.count() == 3
    _send(client, token, deleted=[{"type": "exercise", "id": "p1"}])
    walk = Activity.objects.get()
    assert walk.started_at == parse_datetime("2026-12-05T10:40:00Z") and walk.minutes == 40


def test_walks_far_apart_stay_apart(client, token):
    late = _session("p9", 79, "2026-12-05T12:30:00Z", "2026-12-05T12:50:00Z")
    _send(client, token, [PIECES[0], late])
    assert Activity.objects.count() == 2


OTHER = _session("o1", 0, "2026-12-05T16:00:00Z", "2026-12-05T16:40:00Z", distance_meters=2900)
MORNING = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)


def test_an_other_workout_is_asked_about_and_logged_as_the_answer(client, token):
    from journal import queue
    from journal.models import Clarification
    from trackers.activity import unknown

    _send(client, token, [OTHER])
    assert not Activity.objects.exists()
    q = Clarification.objects.get(status="open")  # asked as soon as it arrives
    assert "16:00 to 16:40 (40 min, 2.9 km)" in q.question
    assert q.choices[0] == "Walk" and q.choices[-1] == "Not a workout"
    queue.answer(q, "Walk")
    a = Activity.objects.get()
    assert (a.kind, a.minutes, a.distance_m) == ("walk", 40, 2900)
    q.job.refresh_from_db()
    assert q.job.status == "done"
    assert unknown.tick(MORNING) == 0  # asked once
    _send(client, token, [OTHER])  # a resend doesn't ask again or log twice
    assert Activity.objects.count() == 1
    from agent.registry import registry

    registry.get("activity").undo_entry(q.job.entry)  # undoing the answer's entry
    assert not Activity.objects.exists()


def test_the_question_shows_in_the_drawer_and_entry(client, token, logged_in):
    from journal.models import Clarification

    _send(client, token, [OTHER])
    q = Clarification.objects.get()
    assert logged_in.get(q.job.entry.get_absolute_url()).status_code == 200
    assert logged_in.get("/").status_code == 200


def test_not_a_workout_logs_nothing(client, token):
    from journal import queue
    from journal.models import Clarification

    _send(client, token, [OTHER])
    queue.answer(Clarification.objects.get(), "Not a workout")
    assert not Activity.objects.exists()


def test_an_other_workout_on_a_walk_is_dropped(client, token):
    from trackers.activity.models import UnknownSession

    on_walk = _session("o2", 0, "2026-12-05T10:05:00Z", "2026-12-05T10:30:00Z")
    _send(client, token, [WALK, on_walk])
    assert Activity.objects.count() == 1 and not UnknownSession.objects.exists()


def test_a_strong_import_after_the_question_dismisses_it(client, token):
    from journal.models import Clarification
    from trackers.activity import unknown
    from trackers.activity.models import UnknownSession

    _send(client, token, [OTHER])
    assert Clarification.objects.get().status == "open"
    gym.log_workout(
        day=datetime(2026, 12, 5).date(),
        exercises=[("Leg Press", [SetData(reps=10, weight_kg=120)])],
        start_time=datetime(2026, 12, 5, 16, 0).time(),
    )
    assert unknown.tick(MORNING) == 0
    assert UnknownSession.objects.get().done
    assert Clarification.objects.get().status == "dismissed"
    # Ben, 7 Dec: it joins the workout (his weight machines are "other workouts").
    assert WatchSession.objects.get().kind == "weights"


def test_the_periodic_pass_claims_and_asks(client, token, monkeypatch):
    from journal import worker

    _send(client, token, [BIKE, OTHER])
    # A workout saved without the signal (e.g. a bulk write) is caught by the tick.
    Workout.objects.bulk_create(
        [Workout(name="Legs", started_at=parse_datetime("2026-12-05T14:00:00Z"))]
    )
    assert Activity.objects.count() == 1
    monkeypatch.setattr(worker.timezone, "now", lambda: MORNING)
    worker.alerts_tick()
    assert WatchSession.objects.get().workout.name == "Legs"
    assert not Activity.objects.exists()
    from journal.models import Clarification

    assert Clarification.objects.filter(status="open").count() == 1


def test_weight_machines_filed_as_other_join_the_gym_workout(client, token):
    """Ben, 7 Dec: Pull Day from Strong at 16:18 for 23 min; the watch had a bike ride
    before it (joined) and weight machines during it, which Samsung Health files as an
    "other workout". That one was dropped as lining up with the workout."""
    from trackers.activity.models import UnknownSession

    Workout.objects.create(
        name="Pull Day",
        started_at=parse_datetime("2026-12-05T16:18:57Z"),
        duration_seconds=1377,
        source="strong",
    )
    bike = _session("b7", 8, "2026-12-05T15:58:26Z", "2026-12-05T16:18:36Z")
    lift = _session("w7", 0, "2026-12-05T16:19:30Z", "2026-12-05T16:42:10Z")
    _send(client, token, [bike, lift])
    kinds = sorted(WatchSession.objects.values_list("kind", flat=True))
    assert kinds == ["indoor bike ride", "weights"]
    assert not Activity.objects.exists() and not UnknownSession.objects.exists()
    _send(client, token, [lift])  # sent again: still one
    assert WatchSession.objects.count() == 2
    titled = _session("w8", 0, "2026-12-05T16:30:00Z", "2026-12-05T16:40:00Z", title="Lat pulldown")
    _send(client, token, [titled])
    assert WatchSession.objects.filter(kind="lat pulldown").exists()

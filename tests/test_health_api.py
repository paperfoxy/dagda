"""Phase 6: Health Connect records from the HC Webhook app (POST /api/health)."""

import json
from datetime import date

import pytest
from django.urls import reverse
from django.utils.dateparse import parse_datetime

from devices.models import Device
from trackers.sleep import services as sleep
from trackers.sleep.models import Night
from trackers.steps import services as steps
from trackers.steps.models import StepBucket, StepDay
from trackers.water.models import Drink
from trackers.weight.models import WeighIn

URL = "/api/health"


@pytest.fixture
def token(db, user):
    _d, token = Device.create_with_token("Phone", allow_entries=False, allow_health=True)
    return token


def _send(client, token, body):
    return client.post(
        URL,
        data=json.dumps(body),
        content_type="application/json; charset=utf-8",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )


def _meta(rid):
    return {"id": rid, "data_origin": "com.example", "last_modified_time": "2026-12-06T08:00:00Z"}


def _hours(day, counts, offset="+00:00"):
    return [
        {
            "count": n,
            "start_time": f"{day}T{h:02d}:00:00{offset}",
            "end_time": f"{day}T{h:02d}:59:59{offset}",
        }
        for h, n in counts
    ]


PAYLOAD = {
    "timestamp": "2026-12-06T09:00:00Z",
    "app_version": "1.9.30",
    "timezone": "UTC",
    "steps": _hours("2026-12-05", [(9, 1200), (13, 3000), (23, 400)])
    + _hours("2026-12-06", [(2, 100), (8, 900)]),
    "sleep": [
        {
            "session_end_time": "2026-12-06T07:10:00Z",
            "duration_seconds": 8 * 3600,
            "stages": [
                {
                    "stage": "DEEP",
                    "start_time": "2026-12-05T23:10:00Z",
                    "end_time": "2026-12-06T00:40:00Z",
                    "duration_seconds": 5400,
                }
            ],
            "metadata": _meta("sleep-1"),
        }
    ],
    "weight": [{"kilograms": 82.35, "time": "2026-12-06T07:30:00Z", "metadata": _meta("w-1")}],
    "body_fat": [{"percentage": 20.0, "time": "2026-12-06T07:30:05Z", "metadata": _meta("f-1")}],
    "basal_metabolic_rate": [{"watts": 85.0, "time": "2026-12-06T07:30:05Z"}],
    "hydration": [
        {
            "liters": 0.3,
            "start_time": "2026-12-06T08:00:00Z",
            "end_time": "2026-12-06T08:00:00Z",
            "metadata": _meta("h-1"),
        }
    ],
    "heart_rate": [{"bpm": 61, "time": "2026-12-06T08:00:00Z"}],
}


def test_a_payload_fills_every_tracker(client, token, settings):
    settings.TIME_ZONE = "UTC"
    r = _send(client, token, PAYLOAD)
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["saved"] == {
        "steps": 5,
        "sleep": 1,
        "weight": 1,
        "body_fat": 1,
        "basal_metabolic_rate": 1,
        "hydration": 1,
    }
    assert body["ignored"] == ["heart_rate"]
    # Dagda days: 02:00 on the 6th still counts to the 5th.
    assert steps.on(date(2026, 12, 5)) == 1200 + 3000 + 400 + 100
    assert steps.on(date(2026, 12, 6)) == 900
    night = Night.objects.get()
    assert night.source == "device" and night.minutes == 480 and night.day == date(2026, 12, 6)
    assert night.stages[0]["stage"] == "deep"
    w = WeighIn.objects.get()
    assert (w.weight_kg, w.fat_kg, w.metabolic_rate_kcal, w.source) == (82.35, 16.5, 1755, "device")
    assert Drink.objects.get().ml == 300


def test_a_resend_changes_nothing_and_an_edit_updates(client, token):
    _send(client, token, PAYLOAD)
    _send(client, token, PAYLOAD)
    assert StepBucket.objects.count() == 5 and Night.objects.count() == 1
    assert WeighIn.objects.count() == 1 and Drink.objects.count() == 1
    edited = {"timestamp": "x", "weight": [dict(PAYLOAD["weight"][0], kilograms=82.0)]}
    _send(client, token, edited)
    assert WeighIn.objects.get().weight_kg == 82.0
    # A bucket resent with a new count replaces the old one.
    _send(client, token, {"steps": _hours("2026-12-06", [(8, 1500)])})
    assert StepBucket.objects.count() == 5


def test_deleted_records_go(client, token):
    _send(client, token, PAYLOAD)
    r = _send(
        client,
        token,
        {
            "deleted": [
                {"type": "sleep", "id": "sleep-1"},
                {"type": "weight", "id": "w-1"},
                {"type": "hydration", "id": "h-1"},
                {"type": "heart_rate", "id": "nope"},
            ]
        },
    )
    assert r.json()["deleted"] == 3
    assert not Night.objects.exists() and not WeighIn.objects.exists()
    assert not Drink.objects.exists()


def test_the_phones_steps_win_over_typed(client, token, settings):
    settings.TIME_ZONE = "UTC"
    StepDay.objects.create(day=date(2026, 12, 6), count=4000, source="typed")
    _send(client, token, {"steps": _hours("2026-12-06", [(8, 900)])})
    assert steps.on(date(2026, 12, 6)) == 900


def test_the_phones_night_wins_over_a_typed_one(client, token, settings):
    settings.TIME_ZONE = "UTC"
    from django.utils.dateparse import parse_datetime

    Night.objects.create(
        asleep_at=parse_datetime("2026-12-05T22:00:00Z"),
        woke_at=parse_datetime("2026-12-06T08:00:00Z"),
        source="typed",
    )
    _send(client, token, PAYLOAD)
    assert sleep.on(date(2026, 12, 6)).source == "device"


def test_a_whole_day_total_keeps_its_date(client, token, settings):
    settings.TIME_ZONE = "UTC"
    day = {"count": 9000, "start_time": "2026-12-04T00:00:00Z", "end_time": "2026-12-05T00:00:00Z"}
    _send(client, token, {"steps": [day]})
    assert steps.on(date(2026, 12, 4)) == 9000


def test_bad_records_are_skipped(client, token):
    r = _send(
        client,
        token,
        {"steps": [{"count": "lots"}, "nonsense"], "weight": [{"kilograms": 82, "time": "soon"}]},
    )
    assert r.status_code == 200 and r.json()["saved"] == {"steps": 0, "weight": 0}


def test_odd_payloads_are_read_not_crashed_on(client, token):
    """Review 4: a time with no offset, a "deleted" that is not a list and a step count
    too big for SQLite each gave a 500, so HC Webhook would resend the payload forever."""
    r = _send(client, token, {"weight": [{"kilograms": 82, "time": "2026-12-05T07:00:00"}]})
    assert r.status_code == 200 and r.json()["saved"] == {"weight": 1}
    assert _send(client, token, {"deleted": 5}).status_code == 200
    huge = {
        "count": 10**30,
        "start_time": "2026-12-05T10:00:00Z",
        "end_time": "2026-12-05T10:15:00Z",
    }
    r = _send(client, token, {"steps": [huge]})
    assert r.status_code == 200 and r.json()["saved"] == {"steps": 0}


def test_only_devices_allowed_health(client, db, user):
    _d, other = Device.create_with_token("Button", allow_entries=True)
    assert _send(client, other, PAYLOAD).status_code == 403
    assert _send(client, "dgd_wrong", PAYLOAD).status_code == 401
    assert not StepBucket.objects.exists()


def test_settings_makes_a_health_token(client, user):
    client.force_login(user)
    client.post(reverse("device_create"), {"name": "Phone HC", "allow_health": "on"})
    device = Device.objects.get(name="Phone HC")
    assert device.allow_health and not device.allow_entries


def test_a_big_first_sync_is_read(client, token):
    """Larger than Django's 2.5 MB form limit, as a first sync of two days can be."""
    beats = [{"bpm": 60, "time": "2026-12-06T08:00:00Z", "pad": "x" * 200}] * 14000
    r = _send(client, token, {"heart_rate": beats, "steps": _hours("2026-12-06", [(8, 900)])})
    assert r.status_code == 200 and r.json()["saved"] == {"steps": 1}


def test_changing_the_resolution_does_not_add_steps_twice(client, token, settings):
    settings.TIME_ZONE = "UTC"
    full = [
        {
            "count": 700,
            "start_time": "2026-12-06T08:03:00Z",
            "end_time": "2026-12-06T08:21:00Z",
            "metadata": {"id": "raw-1"},
        }
    ]
    _send(client, token, {"steps": full})
    quarters = [
        {
            "count": n,
            "start_time": f"2026-12-06T08:{m:02d}:00Z",
            "end_time": f"2026-12-06T08:{m + 15:02d}:00Z",
        }
        for m, n in ((0, 300), (15, 450))
    ]
    _send(client, token, {"steps": quarters})
    assert steps.on(date(2026, 12, 6)) == 750
    _send(client, token, {"steps": quarters})  # sent again: still 750
    assert steps.on(date(2026, 12, 6)) == 750 and StepBucket.objects.count() == 2


def test_a_day_spread_evenly_keeps_its_calendar_date(client, token, settings):
    """HC Webhook spreads a once-a-day record evenly over the hours. The 5am start would
    push 00:00-05:00 onto the day before, so an even day stays on its date (Ben, 6 Dec)."""
    settings.TIME_ZONE = "UTC"
    quarters = []
    for q in range(96):
        h, m = divmod(q * 15, 60)
        end_h, end_m = divmod(q * 15 + 15, 60)
        end = "2026-12-06T00:00:00Z" if end_h == 24 else f"2026-12-05T{end_h:02d}:{end_m:02d}:00Z"
        quarters.append(
            {
                "count": 94 if q % 2 else 93,
                "start_time": f"2026-12-05T{h:02d}:{m:02d}:00Z",
                "end_time": end,
            }
        )
    _send(client, token, {"steps": quarters})
    assert steps.on(date(2026, 12, 5)) == 48 * 93 + 48 * 94
    assert steps.on(date(2026, 12, 4)) is None
    assert steps.hourly(date(2026, 12, 5)) is None  # no real hours to show
    # Real hourly data for the next day still follows the 5am start.
    _send(client, token, {"steps": _hours("2026-12-06", [(2, 100), (9, 2000), (13, 50)])})
    assert steps.on(date(2026, 12, 5)) == 48 * 93 + 48 * 94 + 100
    assert steps.on(date(2026, 12, 6)) == 2050


def test_a_phone_weigh_in_fills_the_typed_one_from_the_same_go(client, token):
    """Review 4 B3: one go on the gym scales gave two weigh-ins (typed and synced)."""
    typed = WeighIn.objects.create(
        measured_at=parse_datetime("2026-12-05T08:40:00Z"), weight_kg=130.0, fat_kg=55
    )
    _send(
        client,
        token,
        {
            "weight": [
                {"kilograms": 130.4, "time": "2026-12-05T08:00:00Z", "metadata": {"id": "w-9"}}
            ]
        },
    )
    w = WeighIn.objects.get()
    assert w.pk == typed.pk and w.weight_kg == 130.4 and w.fat_kg == 55
    assert w.source == "device" and w.external_key == "hc:w-9"


def test_a_bug_in_one_tracker_does_not_lose_the_others(client, token, monkeypatch):
    """Review 4 B6: each tracker saves in its own savepoint and a failure is alerted."""
    from journal.models import Alert
    from trackers.sleep import services as sleep_services

    def broken(records, user):
        raise RuntimeError("boom")

    monkeypatch.setattr(sleep_services, "save_health", broken)
    r = _send(client, token, PAYLOAD)
    assert r.status_code == 200 and r.json()["failed"] == ["sleep"]
    assert StepBucket.objects.exists() and not Night.objects.exists()
    assert Alert.objects.filter(kind="dagda.task_failed").count() == 1

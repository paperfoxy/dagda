"""Phase 5: per-device tokens and the device API."""

import json

import pytest
from django.urls import reverse

from devices.models import Device
from journal import queue
from journal.models import Entry, Job
from trackers.meals import services
from trackers.meals.models import MealItem
from trackers.meals.services import FoodValues


def _post(client, url, token, body=None, **extra):
    return client.post(
        url,
        data=json.dumps(body) if body is not None else "",
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
        **extra,
    )


@pytest.fixture
def phone(db, user):
    return Device.create_with_token("Phone", allow_entries=True, actions=["meals.log"])


@pytest.fixture
def porridge(db):
    food, _ = services.save_food(
        "Porridge",
        FoodValues(basis="serving", kcal=300, protein_g=10, carbs_g=50, fat_g=6),
        estimate=False,
    )
    return food


def test_token_is_stored_only_as_a_hash(phone):
    device, token = phone
    assert token.startswith("dgd_") and token not in device.token_hash
    assert Device.from_token(token) == device
    assert Device.from_token(token + "x") is None


def test_api_needs_a_token_and_skips_the_login(client, db):
    response = client.post(reverse("api_entries"), data="{}", content_type="application/json")
    assert response.status_code == 401
    assert response.json()["ok"] is False


def test_post_entry_queues_it_for_brigit_with_the_device(client, phone, user):
    device, token = phone
    response = _post(client, reverse("api_entries"), token, {"text": "ran 5 km in 27 min"})
    assert response.status_code == 202
    entry = Entry.objects.get(pk=response.json()["entry"])
    assert entry.device == device and entry.source == Entry.Source.API and entry.user == user
    assert entry.jobs.get().kind == Job.Kind.ANALYSE
    status = client.get(reverse("api_entry", args=[entry.pk]), HTTP_AUTHORIZATION=f"Bearer {token}")
    assert status.json()["status"] == "queued"


def test_entry_rules(client, phone):
    _device, token = phone
    assert _post(client, reverse("api_entries"), token, {"text": "  "}).status_code == 400
    assert _post(client, reverse("api_entries"), token, ["x"]).status_code == 400
    bad = client.post(
        reverse("api_entries"),
        data="{nope",
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert bad.status_code == 400


def test_device_without_entries_is_refused(client, db):
    _device, token = Device.create_with_token("Button", allow_entries=False, actions=["meals.log"])
    assert _post(client, reverse("api_entries"), token, {"text": "hi"}).status_code == 403


def test_revoked_token_stops_working(client, phone):
    device, token = phone
    device.revoke()
    assert _post(client, reverse("api_entries"), token, {"text": "hi"}).status_code == 401


def test_quick_log_goes_straight_in_and_undoes(client, phone, porridge):
    device, token = phone
    response = _post(client, reverse("api_quick", args=["meals.log"]), token, {"food": "porridge"})
    assert response.status_code == 201, response.content
    entry = Entry.objects.get(pk=response.json()["entry"])
    assert entry.source == Entry.Source.QUICK and not entry.jobs.exists()
    assert entry.text.startswith("Logged")
    item = MealItem.objects.get()
    assert item.source_entry == entry and item.food == porridge
    assert queue.undo(entry) >= 1
    assert not MealItem.objects.exists()
    with pytest.raises(ValueError):
        queue.rerun(entry)


def test_quick_log_refuses_unknown_food_and_leaves_no_entry(client, phone, porridge):
    _device, token = phone
    response = _post(client, reverse("api_quick", args=["meals.log"]), token, {"food": "Cake"})
    assert response.status_code == 400 and "Cake" in response.json()["error"]
    assert not Entry.objects.exists()


def test_quick_action_checks(client, phone, porridge):
    _device, token = phone
    url = reverse("api_quick", args=["meals.log"])
    assert (
        _post(client, url, token, {"food": "Porridge", "grams": 5, "servings": 1}).status_code
        == 400
    )
    assert _post(client, url, token, {"food": "Porridge", "colour": "red"}).status_code == 400
    assert _post(client, reverse("api_quick", args=["meals.nope"]), token, {}).status_code == 404
    _d, other = Device.create_with_token("Text only", allow_entries=True, actions=[])
    assert _post(client, url, other, {"food": "Porridge"}).status_code == 403


def test_whoami_lists_allowed_actions(client, phone):
    _device, token = phone
    data = client.get(reverse("api_whoami"), HTTP_AUTHORIZATION=f"Bearer {token}").json()
    assert data["device"] == "Phone" and [a["name"] for a in data["actions"]] == ["meals.log"]


def test_rate_limit_per_device(client, phone, settings):
    settings.API_RATE_PER_MINUTE = 2
    _device, token = phone
    codes = [
        client.get(reverse("api_whoami"), HTTP_AUTHORIZATION=f"Bearer {token}").status_code
        for _ in range(3)
    ]
    assert codes == [200, 200, 429]


def test_settings_make_and_revoke_a_device(logged_in):
    response = logged_in.post(
        reverse("device_create"), {"name": "Water button", "actions": ["meals.log", "x.y"]}
    )
    assert response.status_code == 302
    device = Device.objects.get()
    assert device.actions == ["meals.log"] and not device.allow_entries
    token = logged_in.session["devices:new-token"]["token"]
    assert (
        token in logged_in.get(reverse("settings_section", args=["devices"])).content.decode()
    )  # shown once
    assert (
        token not in logged_in.get(reverse("settings_section", args=["devices"])).content.decode()
    )
    logged_in.post(reverse("device_revoke", args=[device.pk]))
    device.refresh_from_db()
    assert device.revoked_at is not None

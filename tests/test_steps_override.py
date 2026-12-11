"""Setting a day's steps by hand (Ben, 11 Dec): it beats the phone, and the phone's steps
after the moment it was set are added on top for the rest of the day."""

from datetime import date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from trackers.steps import services
from trackers.steps.models import StepDay

pytestmark = pytest.mark.django_db

DAY = date(2026, 12, 6)


def at(h, m=0, day=DAY):
    return timezone.make_aware(
        datetime.combine(day, datetime.min.time()) + timedelta(hours=h, minutes=m)
    )


def phone(count, when):
    row, _ = StepDay.objects.update_or_create(day=DAY, source="device", defaults={"count": count})
    StepDay.objects.filter(pk=row.pk).update(updated_at=when)


def sync(count, when):
    """What a Health Connect sync does to the day: new phone total, then settle."""
    phone(count, when)
    services._settle_set(DAY, count, when)


def test_set_by_hand_beats_the_phone_and_typed():
    StepDay.objects.create(day=DAY, count=4000, source="typed")
    phone(5000, at(12))
    services.set_by_hand(DAY, 8000, now=at(13))
    assert services.on(DAY) == 8000


def test_steps_after_it_was_set_go_on_top():
    phone(5000, at(13))  # synced exactly when it was set
    services.set_by_hand(DAY, 8000, now=at(13))
    sync(5600, at(14))
    assert services.on(DAY) == 8600
    sync(6000, at(15))
    assert services.on(DAY) == 9000


def test_steps_between_the_last_sync_and_setting_it_are_not_counted_twice():
    phone(5000, at(13))
    services.set_by_hand(DAY, 8000, now=at(13, 30))  # halfway to the next sync
    sync(5600, at(14))  # 600 in the hour: ~300 before it was set, ~300 after
    assert services.on(DAY) == 8300
    sync(6600, at(15))
    assert services.on(DAY) == 9300


def test_no_phone_count_yet_today():
    services.set_by_hand(DAY, 3000, now=at(11))  # Dagda day starts 5am: 6 h in
    sync(4000, at(13))  # 8 h of the day: 3/4 of it was before it was set
    assert services.on(DAY) == 3000 + 1000


def test_set_after_the_day_ended_stays_put():
    phone(9000, at(23))
    services.set_by_hand(DAY, 12000, now=at(10, day=DAY + timedelta(days=1)))
    sync(9500, at(11, day=DAY + timedelta(days=1)))
    assert services.on(DAY) == 12000


def test_the_phone_going_down_adds_nothing():
    phone(5000, at(13))
    services.set_by_hand(DAY, 8000, now=at(13))
    sync(4000, at(14))
    assert services.on(DAY) == 8000


def test_clearing_goes_back_to_the_phone():
    phone(5000, at(13))
    services.set_by_hand(DAY, 8000, now=at(13))
    assert services.clear_by_hand(DAY)
    assert services.on(DAY) == 5000


def test_page_sets_and_clears(client, django_user_model, settings):
    client.force_login(django_user_model.objects.create_user("ben", password="x"))
    from dagda import days

    today = days.today()
    StepDay.objects.create(day=today, count=5000, source="device")
    url = reverse("steps:set", args=[today.isoformat()])
    assert client.post(url, {"count": "8,000"}).status_code == 302
    assert services.on(today) == 8000
    page = client.get(reverse("steps:day", args=[today.isoformat()])).content.decode()
    assert "set by hand" in page and "Back to the phone" in page
    client.post(url, {"count": "nope"})
    assert services.on(today) == 8000
    client.post(url, {"clear": "1"})
    assert services.on(today) == 5000


def test_cannot_set_a_future_day(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("ben", password="x"))
    from dagda import days

    later = days.today() + timedelta(days=2)
    assert (
        client.post(reverse("steps:set", args=[later.isoformat()]), {"count": "1"}).status_code
        == 404
    )

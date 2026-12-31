"""Settings: the folding sections, and the ones that save as you go."""

import re
from datetime import UTC, datetime

import pytest
from django.urls import reverse

from journal.models import Profile
from journal.settings_views import SECTIONS
from trackers.calendar.models import Calendar
from trackers.water.models import Container


def _url(slug):
    return reverse("settings_section", args=[slug])


def _open(page):
    return re.findall(r'<details class="sx-sec" id="st-(\w+)" open>', page)


@pytest.mark.parametrize("slug", SECTIONS)
def test_a_named_section_is_the_one_open(logged_in, slug):
    page = logged_in.get(_url(slug)).content.decode()
    assert _open(page) == [slug] and f'data-settings="{slug}"' in page
    for other in SECTIONS:
        assert f'id="st-{other}"' in page


def test_settings_opens_on_you(logged_in):
    page = logged_in.get(reverse("settings")).content.decode()
    assert _open(page) == ["you"] and 'data-settings=""' in page


def test_unknown_section_is_a_404(logged_in):
    assert logged_in.get("/settings/nope/").status_code == 404
    assert logged_in.post(_url("system"), {}).status_code == 404


def test_a_change_saves_itself(logged_in, user):
    data = {"height_cm": "180", "day_starts_late": "on"}
    response = logged_in.post(_url("you"), data, headers={"X-Autosave": "1"})
    assert response.status_code == 200
    assert response.json() == {"errors": [], "state": "180 cm, 5am days"}
    assert Profile.objects.get(user=user).height_cm == 180


def test_a_wrong_number_saves_nothing_and_says_why(logged_in, user):
    glass = Container.objects.get(name="glass")
    before = glass.ml
    for data in (
        {"height_cm": "abc", f"container_{glass.pk}": "310"},
        {"height_cm": "180", f"container_{glass.pk}": "9"},
    ):
        response = logged_in.post(_url("you"), data, headers={"X-Autosave": "1"})
        assert response.status_code == 422 and len(response.json()["errors"]) == 1
        glass.refresh_from_db()
        assert glass.ml == before
        assert Profile.objects.get(user=user).height_cm is None


def test_a_section_leaves_the_others_alone(logged_in, user):
    logged_in.post(_url("you"), {"height_cm": "180", "day_starts_late": "on"})
    logged_in.post(_url("look"), {"theme": "terminal"})
    profile = Profile.objects.get(user=user)
    assert profile.height_cm == 180 and profile.day_starts_late and profile.theme == "terminal"


def test_failing_calendar_sync_lights_its_lamp(logged_in):
    assert "sx-lamp" not in logged_in.get(reverse("settings")).content.decode()
    Calendar.objects.create(name="Work", feed_url="https://x.test/a.ics", last_error="404")
    page = logged_in.get(reverse("settings")).content.decode()
    assert "sx-lamp" in page and "read 1 calendar" in page


def test_synced_time_is_local(logged_in, settings):
    settings.CALDAV_URL = "http://docker.test/ben/dagda/"
    home = Calendar.default()
    home.last_synced_at = datetime(2026, 7, 1, 11, 5, tzinfo=UTC)
    home.save()
    assert "Synced 12:05" in logged_in.get(reverse("settings")).content.decode()

"""The log bar on every page (Ben, 8 Dec): a bottom drawer, dashboard included."""

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "name",
    [
        "meals:today",
        "exercise:workout_list",
        "history",
        "settings",
        "body",
        "calendar:agenda",
        "activity_overview",
    ],
)
def test_other_pages_carry_the_log_drawer(logged_in, name):
    url = reverse(name)
    page = logged_in.get(url).content.decode()
    assert 'class="logdock"' in page
    assert f'hx-post="{reverse("dashboard")}"' in page
    assert 'name="text"' in page and "data-enter-sends" in page


def test_dashboard_uses_the_drawer_too(logged_in):
    # Ben, 8 Dec: no log bar at the top of the dashboard any more; the drawer serves it.
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert 'class="logdock"' in page
    assert '<section class="card logcard">' not in page
    assert page.count('name="text"') == 1


def test_logging_from_the_drawer_stays_put(logged_in):
    response = logged_in.post(reverse("dashboard"), {"text": "two eggs"}, HTTP_HX_REQUEST="true")
    assert response.status_code == 204
    assert response.headers["HX-Trigger"] == "dagda:logged"


def test_logged_out_pages_have_no_drawer(client):
    assert 'class="logdock"' not in client.get(reverse("login")).content.decode()

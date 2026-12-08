from datetime import date, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from dagda import days
from trackers.sleep.models import Night
from trackers.water.models import Drink
from trackers.weight import body
from trackers.weight.models import WeighIn

pytestmark = pytest.mark.django_db

TODAY = date(2026, 12, 6)


def _at(day, hh, mm=0):
    return timezone.make_aware(datetime(day.year, day.month, day.day, hh, mm))


def _weigh(day, kg, fat=None, muscle=None):
    return WeighIn.objects.create(
        measured_at=_at(day, 8), weight_kg=kg, fat_kg=fat, muscle_kg=muscle
    )


def test_the_page_renders_empty(logged_in):
    page = logged_in.get(reverse("body")).content.decode()
    assert "No weigh-ins in the last 12 weeks" in page
    assert "No nights yet" in page


def test_the_page_renders_with_data(logged_in):
    today = days.today()  # Dagda's day: before 05:00 it is still yesterday
    for i in range(6):
        _weigh(today - timedelta(weeks=5 - i), 85 - i * 0.5, fat=20 - i * 0.2, muscle=34)
    Night.objects.create(asleep_at=_at(today, 0, 30) - timedelta(hours=1), woke_at=_at(today, 7))
    Drink.objects.create(drunk_at=_at(today, 10), ml=500)
    page = logged_in.get(reverse("body")).content.decode()
    assert "82.5" in page and "bd-trend" in page
    assert "Fat" in page and "kg now" in page
    assert 'class="bd-sbar"' in page
    header = page[page.index("hdr-apps-l") : page.index("</header>")]
    assert 'title="Body" aria-current="page"' in header


def test_weight_change_and_trends():
    _weigh(TODAY - timedelta(weeks=11), 86.0, fat=21.0, muscle=34.0)
    _weigh(TODAY - timedelta(weeks=5), 84.0, fat=20.0)
    _weigh(TODAY - timedelta(days=1), 82.5, fat=19.0, muscle=34.5)
    w = body.weight(TODAY, 180)
    assert w["latest"].weight_kg == 82.5
    assert w["d4"] == -1.5 and w["d12"] == -3.5
    assert w["bmi"] == 25.5
    assert w["fat"]["change"] == -2.0 and w["fat"]["now"] == 19.0
    assert w["muscle"]["change"] == 0.5  # only the two weigh-ins with muscle


def test_one_weigh_in_has_no_change_or_trends():
    _weigh(TODAY, 82.0, fat=18.0)
    w = body.weight(TODAY, None)
    assert w["d4"] is None and w["d12"] is None and w["fat"] is None and w["bmi"] is None


def test_a_night_sits_on_the_timeline():
    monday = date(2026, 11, 30)
    Night.objects.create(asleep_at=_at(monday, 0) - timedelta(hours=1), woke_at=_at(monday, 7))
    s = body.sleep(monday, TODAY, 8)
    row = s["rows"][0]
    # 23:00 is 5 h into a 24 h timeline from 18:00, and 8 h long.
    bar = row["bars"][0]
    assert bar["left"] == 20.83 and bar["width"] == 33.33 and row["hit"]
    assert s["avg"] == 8.0 and s["count"] == 1


def test_an_evening_nap_joins_the_night_after_it():
    """Ben (7 Dec): "napped 2030 to 2330" then bed: both pieces are Tuesday's night."""
    monday, tuesday = date(2026, 11, 30), date(2026, 12, 1)
    Night.objects.create(asleep_at=_at(monday, 20, 30), woke_at=_at(monday, 23, 30))
    Night.objects.create(asleep_at=_at(tuesday, 1), woke_at=_at(tuesday, 7))
    # An afternoon nap stays on its own day, apart from the night.
    Night.objects.create(asleep_at=_at(tuesday, 15), woke_at=_at(tuesday, 16))
    s = body.sleep(monday, TODAY, 8)
    mon, tue = s["rows"][0], s["rows"][1]
    assert mon["night"] is None and not mon.get("bars")
    assert tue["hours"] == 9.0 and len(tue["bars"]) == 2 and tue["hit"]
    assert [b["left"] for b in tue["bars"]] == [10.42, 29.17]  # 20:30, 01:00 from 18:00
    assert len(tue["naps"]) == 1 and tue["nap_length"] == "1 h"
    assert body.latest_night().hours == 9.0


def test_water_counts_each_drink_once():
    monday = date(2026, 11, 30)
    Drink.objects.create(drunk_at=_at(monday, 10), ml=600, count=2)  # "2 glasses"
    Drink.objects.create(drunk_at=_at(monday, 14), ml=2000)
    w = body.water(monday, TODAY, 2500)
    assert w["rows"][0]["ml"] == 2600 and w["rows"][0]["hit"] and w["hit"] == 1


def test_the_dashboard_body_card(logged_in):
    today = days.today()  # Dagda's day: before 05:00 it is still yesterday
    _weigh(today - timedelta(weeks=5), 84.0)
    _weigh(today - timedelta(days=1), 82.5)
    Night.objects.create(asleep_at=_at(today, 0) - timedelta(hours=1), woke_at=_at(today, 7))
    page = logged_in.get(reverse("dashboard")).content.decode()
    card = page[page.index("widget-weight") :]
    assert "82.5 kg" in card and "-1.5" in card and "8.0h" in card and "sleep avg wk" in card


def test_the_dashboard_body_card_with_nothing_logged(logged_in):
    page = logged_in.get(reverse("dashboard")).content.decode()
    assert "No weigh-ins yet" in page

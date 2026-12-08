"""Gym sessions tagged at the gym or at home (Ben, 8 Dec)."""

from datetime import timedelta

import pytest

from tests.test_exercise_page import WEEK, _workout
from trackers.exercise import page

pytestmark = pytest.mark.django_db


def _home(d, name="Push"):
    w = _workout(d, name)
    w.at_home = True
    w.save(update_fields=["at_home"])
    return w


def test_home_sessions_are_not_gym_visits():
    _workout(WEEK, "Push")
    _home(WEEK + timedelta(days=1))
    _home(WEEK - timedelta(days=7))
    gym = page.gym_tracker(WEEK)
    assert gym["visits"] == 1
    assert gym["lamps"] == ["lit", "", "", ""]
    assert gym["total"] == 1


def test_home_and_gym_same_day_is_one_visit():
    _home(WEEK)
    _workout(WEEK, "Pull")
    assert page.gym_tracker(WEEK)["visits"] == 1

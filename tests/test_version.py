import re
import tomllib
from pathlib import Path

from django.urls import reverse

from dagda import __version__


def test_version_matches_pyproject_and_scheme():
    pyproject = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text())
    assert pyproject["project"]["version"] == __version__
    assert re.fullmatch(r"0\.\d+\.\d+", __version__)


def test_version_shows_when_logged_out(client):
    assert f"v{__version__}" in client.get(reverse("login")).content.decode()


def test_version_shows_when_logged_in(logged_in):
    assert f"v{__version__}" in logged_in.get(reverse("dashboard")).content.decode()


def test_every_tracker_has_a_version():
    from agent.registry import registry

    for tracker in registry.all():
        assert re.fullmatch(r"\d+\.\d+\.\d+", tracker.version), tracker.slug


def test_tracker_pages_show_the_tracker_version(logged_in):
    from agent.registry import registry

    meals = registry.get("meals")
    page = logged_in.get(reverse("meals:today")).content.decode()
    assert f"Meals v{meals.version}" in page
    dashboard = logged_in.get(reverse("dashboard")).content.decode()
    assert "Meals v" not in dashboard


def test_settings_lists_versions(logged_in):
    page = logged_in.get(reverse("settings")).content.decode()
    assert "Versions" in page and "Exercise" in page and "Meals" in page

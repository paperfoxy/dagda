import re
import tomllib
from pathlib import Path

from django.urls import reverse

from dagda import __version__


def test_version_matches_pyproject_and_scheme():
    pyproject = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text())
    assert pyproject["project"]["version"] == __version__
    assert re.fullmatch(r"0\.\d+\.\d+", __version__)


def test_versions_show_only_in_settings(logged_in):
    from agent.registry import registry

    settings_page = logged_in.get(reverse("settings_section", args=["system"])).content.decode()
    assert f"v{__version__}" in settings_page
    for tracker in registry.all():
        assert f"v{tracker.version}" in settings_page
    for name in ("dashboard", "meals:today", "exercise:workout_list"):
        assert f"v{__version__}" not in logged_in.get(reverse(name)).content.decode()


def test_version_hidden_when_logged_out(client):
    assert f"v{__version__}" not in client.get(reverse("login")).content.decode()


def test_every_tracker_has_a_version():
    from agent.registry import registry

    for tracker in registry.all():
        assert re.fullmatch(r"\d+\.\d+\.\d+", tracker.version), tracker.slug


def test_settings_lists_versions(logged_in):
    page = logged_in.get(reverse("settings_section", args=["system"])).content.decode()
    assert "Versions" in page and "Gym" in page and "Meals" in page

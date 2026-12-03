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

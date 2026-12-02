import pytest
from django.core.exceptions import ImproperlyConfigured

from dagda.env import env_bool, env_int, env_list, env_str


def test_required_variable_missing_raises(monkeypatch):
    monkeypatch.delenv("DAGDA_SECRET_KEY", raising=False)
    with pytest.raises(ImproperlyConfigured, match="DAGDA_SECRET_KEY"):
        env_str("DAGDA_SECRET_KEY", required=True)


def test_empty_required_variable_raises(monkeypatch):
    monkeypatch.setenv("DAGDA_SECRET_KEY", "")
    with pytest.raises(ImproperlyConfigured):
        env_str("DAGDA_SECRET_KEY", required=True)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("true", True), ("1", True), ("YES", True), ("false", False), ("0", False), ("", False)],
)
def test_env_bool(monkeypatch, raw, expected):
    monkeypatch.setenv("X_FLAG", raw)
    assert env_bool("X_FLAG") is expected


def test_env_bool_rejects_nonsense(monkeypatch):
    monkeypatch.setenv("X_FLAG", "maybe")
    with pytest.raises(ImproperlyConfigured):
        env_bool("X_FLAG")


def test_env_bool_default(monkeypatch):
    monkeypatch.delenv("X_FLAG", raising=False)
    assert env_bool("X_FLAG", default=True) is True


def test_env_int(monkeypatch):
    monkeypatch.setenv("X_NUM", "42")
    assert env_int("X_NUM", 1) == 42
    monkeypatch.setenv("X_NUM", "forty")
    with pytest.raises(ImproperlyConfigured):
        env_int("X_NUM", 1)


def test_env_list(monkeypatch):
    monkeypatch.setenv("X_LIST", "coeus.lan, localhost,,")
    assert env_list("X_LIST") == ["coeus.lan", "localhost"]
    monkeypatch.delenv("X_LIST")
    assert env_list("X_LIST", default=["a"]) == ["a"]


def test_debug_is_off_by_default(settings):
    assert settings.DEBUG is False

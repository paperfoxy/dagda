import pytest
from django.utils import timezone

from journal import queue


@pytest.fixture
def user(django_user_model):
    return django_user_model.objects.create_user(username="ben", password="a-long-test-password")


@pytest.fixture
def logged_in(client, user):
    client.force_login(user)
    return client


@pytest.fixture
def now():
    return timezone.now()


@pytest.fixture
def enqueue(db):
    def _enqueue(text="bench 3x8 at 60"):
        return queue.enqueue_entry(text)

    return _enqueue


@pytest.fixture(autouse=True)
def _clear_cache():
    """Rate limits and login lockouts live in the cache; start each test clean."""
    from django.core.cache import caches

    for name in ("default", "memory"):
        caches[name].clear()
    yield
    for name in ("default", "memory"):
        caches[name].clear()


@pytest.fixture(autouse=True)
def _day_start():
    """Dagda's day-start setting is cached per process; read it afresh in each test."""
    from dagda import days

    days.forget()
    yield
    days.forget()

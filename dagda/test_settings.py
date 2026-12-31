"""Settings for the test suite: a throwaway key and an in-memory database."""

import os

os.environ.setdefault("DAGDA_SECRET_KEY", "test-only-not-secret")
os.environ.setdefault("DAGDA_DEBUG", "false")

from dagda.settings import *  # noqa: E402,F403

# DAGDA_TEST_DATABASE_URL=postgres://... runs the suite on PostgreSQL (the live VM's
# database); Django makes and drops a test_<name> database there.
if os.environ.get("DAGDA_TEST_DATABASE_URL"):
    DATABASES = {"default": database_from_url(os.environ["DAGDA_TEST_DATABASE_URL"])}  # noqa: F405
    DATABASES["default"]["CONN_MAX_AGE"] = 0
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
# WhiteNoise warns when STATIC_ROOT hasn't been collected; tests don't need it.
MIDDLEWARE = [m for m in MIDDLEWARE if "whitenoise" not in m]  # noqa: F405
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    "memory": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "memory"},
}

# Scripted replies are counted call by call; tests/test_second_look.py turns this on.
LLM_SECOND_LOOK = False

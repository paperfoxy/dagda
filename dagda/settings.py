"""Django settings for Dagda.

Everything that differs between machines comes from environment variables.
In development they can live in a git-ignored `.env` file next to manage.py
(see `.env.example`).
"""

from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

from dagda.env import env_bool, env_int, env_list, env_str

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

# --- Core -------------------------------------------------------------------

SECRET_KEY = env_str("DAGDA_SECRET_KEY", required=True)
DEBUG = env_bool("DAGDA_DEBUG", default=False)
ALLOWED_HOSTS = env_list("DAGDA_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
CSRF_TRUSTED_ORIGINS = env_list("DAGDA_CSRF_TRUSTED_ORIGINS")

# --- Outside access (Phase 5) -------------------------------------------------
# DAGDA_PUBLIC_URL is the https:// address Pangolin serves Dagda on. Setting it adds the
# host to ALLOWED_HOSTS and CSRF_TRUSTED_ORIGINS and trusts the proxy's
# X-Forwarded-Proto header, so Django knows those requests arrived over HTTPS.
PUBLIC_URL = env_str("DAGDA_PUBLIC_URL", "").rstrip("/")
if PUBLIC_URL:
    if not PUBLIC_URL.startswith("https://"):
        raise ImproperlyConfigured("DAGDA_PUBLIC_URL must start with https://.")
    if DEBUG:
        # Ben's rule: DEBUG is always off on the exposed instance (it shows code and settings).
        raise ImproperlyConfigured("DAGDA_DEBUG must be false when DAGDA_PUBLIC_URL is set.")
    _public_host = PUBLIC_URL.removeprefix("https://").split("/")[0].split(":")[0]
    if _public_host not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(_public_host)
    if PUBLIC_URL not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(PUBLIC_URL)
BEHIND_PROXY = env_bool("DAGDA_BEHIND_PROXY", default=bool(PUBLIC_URL))
if BEHIND_PROXY:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# The addresses the proxy connects from (on the live VM: esus, the VM that runs Newt).
# Forwarded headers from anywhere else are dropped (dagda.security.TrustedProxyMiddleware),
# so a machine reaching port 8000 directly can't claim HTTPS or another address. Empty
# trusts every caller, as before.
PROXY_IPS = env_list("DAGDA_PROXY_IPS")

# Cookies are marked Secure on every HTTPS request (dagda.security.SecureCookiesMiddleware),
# so the Pangolin address gets secure cookies while plain http on the home network still
# works. DAGDA_SECURE_COOKIES=true forces them everywhere (then the LAN address can't log in).
SECURE_COOKIES = env_bool("DAGDA_SECURE_COOKIES", default=False)
SESSION_COOKIE_SECURE = SECURE_COOKIES
CSRF_COOKIE_SECURE = SECURE_COOKIES
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = env_int("DAGDA_SESSION_DAYS", 30) * 24 * 3600
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"

# Failed logins: after this many from one address in LOGIN_LOCK_MINUTES, that address is
# refused until the window passes.
LOGIN_MAX_FAILURES = env_int("DAGDA_LOGIN_MAX_FAILURES", 5)
LOGIN_LOCK_MINUTES = env_int("DAGDA_LOGIN_LOCK_MINUTES", 15)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.humanize",
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "agent",
    "journal",
    "devices",
    "alerts",
    "trackers.exercise",
    "trackers.activity",
    "trackers.meals",
    "trackers.weight",
    "trackers.water",
    "trackers.sleep",
    "trackers.steps",
    "trackers.calendar",
    "trackers.stock",
    "trackers.goals",
]

MIDDLEWARE = [
    "dagda.security.TrustedProxyMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Every view needs a login unless it is marked with @login_not_required.
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "dagda.security.SecureCookiesMiddleware",
]

ROOT_URLCONF = "dagda.urls"
WSGI_APPLICATION = "dagda.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "dagda.context_processors.site",
            ],
        },
    },
]

# --- Database ---------------------------------------------------------------
# The live VM uses PostgreSQL: set DAGDA_DATABASE_URL, e.g. postgres:///dagda (local
# socket, the dagda system user logs in as the dagda role with no password) or
# postgres://user:password@host:5432/name. Without it Dagda uses SQLite at DAGDA_DB_PATH,
# which is what coeus and the demo database use.
# SQLite runs in WAL mode so the web app and the worker can use it at the same time.

DATABASE_URL = env_str("DAGDA_DATABASE_URL", "")


def database_from_url(url: str) -> dict:
    """Django's DATABASES entry for a postgres:// URL."""
    from urllib.parse import parse_qsl, unquote, urlsplit

    parts = urlsplit(url)
    if parts.scheme not in ("postgres", "postgresql"):
        raise ImproperlyConfigured(
            "DAGDA_DATABASE_URL must start with postgres:// (leave it unset for SQLite)."
        )
    name = unquote(parts.path.lstrip("/"))
    if not name:
        raise ImproperlyConfigured(
            "DAGDA_DATABASE_URL needs a database name, e.g. postgres:///dagda"
        )
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": name,
        "USER": unquote(parts.username or ""),
        "PASSWORD": unquote(parts.password or ""),
        "HOST": unquote(parts.hostname or ""),
        "PORT": str(parts.port or ""),
        # Keep connections open between requests, checking them before reuse.
        "CONN_MAX_AGE": 600,
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": dict(parse_qsl(parts.query)),
    }


if DATABASE_URL:
    DATABASES = {"default": database_from_url(DATABASE_URL)}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": env_str("DAGDA_DB_PATH", str(BASE_DIR / "db.sqlite3")),
            "OPTIONS": {
                "timeout": 5,
                "transaction_mode": "IMMEDIATE",
                "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
            },
        }
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Auth -------------------------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

# --- Locale -----------------------------------------------------------------

LANGUAGE_CODE = "en-gb"
TIME_ZONE = env_str("DAGDA_TIME_ZONE", "Europe/London")
USE_I18N = True
USE_TZ = True

# --- Static files -----------------------------------------------------------

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = Path(env_str("DAGDA_STATIC_ROOT", str(BASE_DIR / "staticfiles")))
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# --- Cache ------------------------------------------------------------------
# In the database, so gunicorn's workers share rate-limit counters. Create the table with
# `manage.py createcachetable` (restart.sh and the README's deploy steps run it).

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "dagda_cache",
    },
    # Each process's own, for what is only kept to save working it out again (journal.chat).
    "memory": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "OPTIONS": {"MAX_ENTRIES": 1000},
    },
}

# --- Logging ----------------------------------------------------------------

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": env_str("DAGDA_LOG_LEVEL", "INFO")},
}

# --- Dagda ------------------------------------------------------------------

LLM_BASE_URL = env_str("LLM_BASE_URL", "http://brigit.lan:8080/v1")
LLM_MODEL = env_str("LLM_MODEL", "")
LLM_TIMEOUT_S = env_int("LLM_TIMEOUT_S", 300)
DAGDA_TRACKERS = env_list(
    "DAGDA_TRACKERS",
    default=[
        "exercise",
        "activity",
        "meals",
        "weight",
        "water",
        "sleep",
        "steps",
        "calendar",
        "stock",
    ],
)
# Qwen3-style "thinking" before answering. Slower on CPU; worth it mainly for splitting.
LLM_THINKING_ANALYSE = env_bool("LLM_THINKING_ANALYSE", default=False)
# Force the analyse reply into the plan's JSON schema with a llama.cpp grammar.
# Off by default: the JSON shape is in the prompt and the reply is validated.
# Qwen4 answered {"tasks":[]} to short entries with the grammar and thinking off
# (5 Dec); without it both Qwen4 and Qwen3.6 split entries correctly, no slower.
LLM_ANALYSE_SCHEMA = env_bool("LLM_ANALYSE_SCHEMA", default=False)
LLM_THINKING_TASKS = env_bool("LLM_THINKING_TASKS", default=False)
# brigit checks each question it wants to ask before it reaches the person (one more call).
LLM_SECOND_LOOK = env_bool("LLM_SECOND_LOOK", default=True)
# One brigit handles the whole message with every tool it needs (agent.whole), instead of
# splitting it into rewritten tasks (Ben, 23 Dec). Off goes back to splitting.
LLM_WHOLE_MESSAGE = env_bool("LLM_WHOLE_MESSAGE", default=False)
# One running conversation instead of starting afresh with each message (agent.conversation;
# Ben, 24 Dec). Means LLM_WHOLE_MESSAGE too. Needs a llama-server context of 48k or more.
LLM_CONVERSATION = env_bool("LLM_CONVERSATION", default=False)
LLM_CONTEXT_TOKENS = env_int("LLM_CONTEXT_TOKENS", 32768)  # llama-server's --ctx-size
LLM_LOG_CALLS = env_bool("LLM_LOG_CALLS", default=True)
LLM_LOG_DAYS = env_int("LLM_LOG_DAYS", 30)
# Dotted path to a factory returning an LLM client; empty means llama.cpp. Used by tests.
DAGDA_LLM_CLIENT = env_str("DAGDA_LLM_CLIENT", "")

# --- Device API and alerts (Phase 5) ------------------------------------------

# Requests per minute one device token may make.
API_RATE_PER_MINUTE = env_int("DAGDA_API_RATE_PER_MINUTE", 30)

# ntfy push alerts. Server and topic are not secret but differ per setup; the token is.
NTFY_URL = env_str("NTFY_URL", "").rstrip("/")  # e.g. https://ntfy.example.org
NTFY_TOPIC = env_str("NTFY_TOPIC", "")
NTFY_TOKEN = env_str("NTFY_TOKEN", "")  # access token (tk_...), if the server needs one
NTFY_USER = env_str("NTFY_USER", "")  # or a username and password
NTFY_PASSWORD = env_str("NTFY_PASSWORD", "")
NTFY_TIMEOUT_S = env_int("NTFY_TIMEOUT_S", 10)

# Calendar sync (Phase 7): the address of Dagda's own calendar on a CalDAV server
# (Radicale), e.g. http://docker.lan:5232/ben/dagda/. Unset: nothing syncs.
CALDAV_URL = env_str("CALDAV_URL", "")
CALDAV_USERNAME = env_str("CALDAV_USERNAME", "")
CALDAV_PASSWORD = env_str("CALDAV_PASSWORD", "")
CALDAV_SYNC_MINUTES = env_int("CALDAV_SYNC_MINUTES", 5)
# The calendar's name, in Dagda and on the server (what DAVx5 and the phone show).
# Unset: taken from the last part of CALDAV_URL (.../ben/life/ is "Life"), else "Dagda".
CALDAV_CALENDAR_NAME = env_str("CALDAV_CALENDAR_NAME", "")

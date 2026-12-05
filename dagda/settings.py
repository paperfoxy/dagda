"""Django settings for Dagda.

Everything that differs between machines comes from environment variables.
In development they can live in a git-ignored `.env` file next to manage.py
(see `.env.example`).
"""

from pathlib import Path

from dotenv import load_dotenv

from dagda.env import env_bool, env_int, env_list, env_str

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

# --- Core -------------------------------------------------------------------

SECRET_KEY = env_str("DAGDA_SECRET_KEY", required=True)
DEBUG = env_bool("DAGDA_DEBUG", default=False)
ALLOWED_HOSTS = env_list("DAGDA_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
CSRF_TRUSTED_ORIGINS = env_list("DAGDA_CSRF_TRUSTED_ORIGINS")

# Dagda is served over plain HTTP on the home network by default. Set this to true
# once it sits behind HTTPS (e.g. a reverse proxy) so cookies are only sent securely.
SECURE_COOKIES = env_bool("DAGDA_SECURE_COOKIES", default=False)
SESSION_COOKIE_SECURE = SECURE_COOKIES
CSRF_COOKIE_SECURE = SECURE_COOKIES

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
    "trackers.exercise",
    "trackers.meals",
]

MIDDLEWARE = [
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
# SQLite in WAL mode so the web app and the worker can use it at the same time.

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
DAGDA_TRACKERS = env_list("DAGDA_TRACKERS", default=["exercise", "meals"])
# Qwen3-style "thinking" before answering. Slower on CPU; worth it mainly for splitting.
LLM_THINKING_ANALYSE = env_bool("LLM_THINKING_ANALYSE", default=False)
LLM_THINKING_TASKS = env_bool("LLM_THINKING_TASKS", default=False)
LLM_LOG_CALLS = env_bool("LLM_LOG_CALLS", default=True)
LLM_LOG_DAYS = env_int("LLM_LOG_DAYS", 30)
# Dotted path to a factory returning an LLM client; empty means llama.cpp. Used by tests.
DAGDA_LLM_CLIENT = env_str("DAGDA_LLM_CLIENT", "")

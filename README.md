# Dagda

A local life tracker. You type what happened in plain English ("had porridge and a coffee,
ran 5k"), and a local LLM (llama.cpp) turns it into updates across your trackers: meals,
exercise, steps, calendar, inventory, meal plans and chores. Everything runs on your own
network.

> **Status:** Phase 0 (foundations) of a ten-phase rebuild. The project skeleton, login,
> configuration, tests and CI are in place. The log box, entries, the LLM worker and the
> trackers come in the next phases.

## Requirements

- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/) for dependencies (`pip install uv`, or see its docs)

## Quick start (development)

```bash
uv sync                          # create .venv and install pinned dependencies
cp .env.example .env             # then set DAGDA_SECRET_KEY (see below)
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver 0.0.0.0:8000
```

Generate a secret key with:

```bash
uv run python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
```

Every page needs a login, apart from `/login/` and the `/healthz` health check.

## Configuration

All settings come from environment variables. In development they can live in a
git-ignored `.env` file next to `manage.py`.

| Variable | Default | Notes |
| --- | --- | --- |
| `DAGDA_SECRET_KEY` | none, required | Long random string. Never commit it. |
| `DAGDA_DEBUG` | `false` | Turn on only for local development. |
| `DAGDA_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated, e.g. `coeus.lan`. |
| `DAGDA_CSRF_TRUSTED_ORIGINS` | empty | Full origins, e.g. `http://coeus.lan:8000`. |
| `DAGDA_SECURE_COOKIES` | `false` | Set to `true` once Dagda is served over HTTPS. |
| `DAGDA_DB_PATH` | `./db.sqlite3` | Keep it outside the checkout in production. |
| `DAGDA_STATIC_ROOT` | `./staticfiles` | Where `collectstatic` writes. |
| `DAGDA_TIME_ZONE` | `Europe/London` | Used for "today" everywhere. |
| `DAGDA_LOG_LEVEL` | `INFO` | |
| `LLM_BASE_URL` | `http://brigit.lan:8080/v1` | OpenAI-style llama.cpp endpoint (used from Phase 1). |
| `LLM_MODEL` | empty | Model name the server expects. |
| `LLM_TIMEOUT_S` | `120` | Per request. |
| `DAGDA_TRACKERS` | `meals,exercise` | Which trackers are switched on. |

SQLite runs in WAL mode with a 5 second busy timeout, so the web app and the background
worker (Phase 1) can share the database.

## Running in production

On the server (e.g. coeus):

```bash
uv sync --no-dev
uv run python manage.py migrate
uv run python manage.py collectstatic --noinput
uv run gunicorn dagda.wsgi --bind 0.0.0.0:8000 --workers 2
```

Static files are served by WhiteNoise, so no separate web server is needed on the LAN.
`GET /healthz` returns `{"status": "ok"}` for monitoring. Back up the database with
`sqlite3 <db> ".backup <file>"` rather than copying the file while Dagda is running.

## Development

```bash
uv run pytest                    # tests
uv run ruff check .              # lint
uv run ruff format .             # format
```

GitHub Actions runs lint, `manage.py check`, a missing-migrations check and the tests on
every push to `main` and every pull request.

## Layout

```
dagda/      project settings (read from the environment), URLs, WSGI
journal/    entries, jobs and the dashboard (grows in Phase 1)
templates/  base layout and login page
static/     CSS
tests/      pytest suite
```

## Roadmap

0. Foundations: configuration, login, tests, CI (this phase)
1. Core pipeline: entries, a job queue and worker, the LLM client, the tracker contract,
   exercise with Strong CSV import
2. Meals rebuild
3. Clarifying questions that pause and resume a job
4. Interface: one dashboard, entry history with undo
5. Steps and calendar (CalDAV sync)
6. Inventory and shopping list
7. Meal planning
8. Analysis and goals
9. Chores, the "what needs doing" board and ntfy alerts

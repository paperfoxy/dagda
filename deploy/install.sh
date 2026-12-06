#!/usr/bin/env bash
# First-time setup of Dagda on the live VM (Debian/Ubuntu). Run as root from the checkout:
#   sudo bash deploy/install.sh
# It is safe to run again. Afterwards, deploy/update.sh pulls and restarts.
set -euo pipefail

APP=/opt/dagda
DATA=/var/lib/dagda

id dagda >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin dagda
mkdir -p "$DATA"
chown dagda:dagda "$DATA"
chmod 750 "$DATA"

if [[ "$(pwd)" != "$APP" ]]; then
  echo "Run this from $APP (clone the repo there first)." >&2
  exit 1
fi
if [[ ! -f .env ]]; then
  cp deploy/live.env.example .env
  echo "Created .env from deploy/live.env.example: set DAGDA_SECRET_KEY, then run this again."
  exit 1
fi
chown root:dagda .env
chmod 640 .env
chown -R dagda:dagda "$APP"

command -v uv >/dev/null || { echo "Install uv first: https://docs.astral.sh/uv/" >&2; exit 1; }

# PostgreSQL: a dagda role and database, reached over the local socket. The dagda system
# user logs in as the dagda role with no password (peer auth). Skipped if .env has no
# DAGDA_DATABASE_URL (then Dagda uses SQLite at DAGDA_DB_PATH).
if grep -q '^DAGDA_DATABASE_URL=postgres' .env; then
  command -v psql >/dev/null || { echo "Install PostgreSQL first: apt install postgresql" >&2; exit 1; }
  systemctl enable --now postgresql
  if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='dagda'" | grep -q 1; then
    sudo -u postgres createuser dagda
  fi
  if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='dagda'" | grep -q 1; then
    sudo -u postgres createdb -O dagda -E UTF8 dagda
  fi
fi
sudo -u dagda uv sync --no-dev --frozen
sudo -u dagda .venv/bin/python manage.py migrate --noinput
sudo -u dagda .venv/bin/python manage.py createcachetable
sudo -u dagda .venv/bin/python manage.py collectstatic --noinput
sudo -u dagda .venv/bin/python manage.py check --deploy --fail-level ERROR

install -m 644 deploy/dagda-web.service deploy/dagda-worker.service \
  deploy/dagda-alerts.service deploy/dagda-alerts.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now dagda-web dagda-worker dagda-alerts.timer
echo "Dagda is running. Make your login with:"
echo "  sudo -u dagda $APP/.venv/bin/python $APP/manage.py createsuperuser"

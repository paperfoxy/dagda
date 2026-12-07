#!/usr/bin/env bash
# First-time setup of Dagda on the live VM (Debian/Ubuntu). Run as root from the checkout:
#   sudo bash deploy/install.sh
# It is safe to run again. Afterwards, deploy/update.sh pulls and restarts, and the
# deploy webhook runs it on every push to the live branch.
set -euo pipefail

APP=/opt/dagda
DATA=/var/lib/dagda

id dagda >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin dagda
id dagda-hook >/dev/null 2>&1 || useradd --system --no-create-home --home /nonexistent \
  --shell /usr/sbin/nologin dagda-hook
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
# The code and .git belong to root, so the app user can't change what root's git and
# update.sh later run. dagda owns only what uv and collectstatic write.
chown -R root:root "$APP"
chown root:dagda .env
mkdir -p .venv staticfiles .cache .local
chown -R dagda:dagda .venv staticfiles .cache .local

# Deploy webhook settings, root only. Made once with a random secret.
if [[ ! -f /etc/dagda-deploy.env ]]; then
  secret=$(python3 -c "import secrets; print(secrets.token_hex(32))")
  sed "s/^DAGDA_HOOK_SECRET=.*/DAGDA_HOOK_SECRET=$secret/" deploy/deploy.env.example \
    > /etc/dagda-deploy.env
  echo "Made /etc/dagda-deploy.env. Webhook secret for Gitea: $secret"
fi
chown root:root /etc/dagda-deploy.env
chmod 600 /etc/dagda-deploy.env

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
  deploy/dagda-alerts.service deploy/dagda-alerts.timer \
  deploy/dagda-hook.service deploy/dagda-deploy.service deploy/dagda-deploy.path \
  /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now dagda-web dagda-worker dagda-alerts.timer dagda-hook dagda-deploy.path
echo "Dagda is running. Make your login with:"
echo "  sudo -u dagda $APP/.venv/bin/python $APP/manage.py createsuperuser"

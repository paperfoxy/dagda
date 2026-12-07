#!/usr/bin/env bash
set -euo pipefail

# Load .env for tokens
set -a
source .env
set +a

# Kill existing screen sessions (ignore errors if none exist)
screen -S web -X quit 2>/dev/null || true
screen -S worker -X quit 2>/dev/null || true

# Also catch any strays not in screen
pkill -f "manage.py runserver" 2>/dev/null || true
pkill -f "manage.py run_worker" 2>/dev/null || true

# Sync the repos
curl --request POST --url https://git.paperfox.uk/api/v1/repos/ben/dagda/mirror-sync -H "Authorization: token ${GIT_MIRROR_TOKEN}"
sleep 5
git pull

# Run an optional management command (e.g. migrate) while services are down
if [[ $# -gt 0 ]]; then
  echo "Running: manage.py $*"
  uv run python manage.py "$@"
fi

# The rate limiter and login lockout keep counts in a database cache table (Phase 5).
uv run python manage.py createcachetable

# Start in fresh screen sessions
screen -dmS web uv run python manage.py runserver 0.0.0.0:8000
screen -dmS worker uv run python manage.py run_worker

echo "Started screen sessions:"
echo "  screen -r web"
echo "  screen -r worker"

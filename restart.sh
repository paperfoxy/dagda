#!/usr/bin/env bash
set -euo pipefail

# Kill existing screen sessions (ignore errors if none exist)
screen -S web -X quit 2>/dev/null || true
screen -S worker -X quit 2>/dev/null || true

# Also catch any strays not in screen
pkill -f "manage.py runserver" 2>/dev/null || true
pkill -f "manage.py run_worker" 2>/dev/null || true

sleep 1

# Start in fresh screen sessions
screen -dmS web uv run python manage.py runserver 0.0.0.0:8000
screen -dmS worker uv run python manage.py run_worker

echo "Started screen sessions:"
echo "  screen -r web"
echo "  screen -r worker"
#!/usr/bin/env bash
# Update the live VM to the latest main and restart. Run as root in /opt/dagda:
#   sudo bash deploy/update.sh
set -euo pipefail
cd /opt/dagda
sudo -u dagda git pull --ff-only
sudo -u dagda uv sync --no-dev --frozen
sudo -u dagda .venv/bin/python manage.py migrate --noinput
sudo -u dagda .venv/bin/python manage.py createcachetable
sudo -u dagda .venv/bin/python manage.py collectstatic --noinput
systemctl restart dagda-web dagda-worker
systemctl --no-pager --lines=0 status dagda-web dagda-worker

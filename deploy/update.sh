#!/usr/bin/env bash
# Update the live VM from the deploy branch (default: live) and restart. Run as root:
#   sudo bash /opt/dagda/deploy/update.sh
# dagda-deploy.service runs it on every push to the branch (see deploy/README.md).
# git runs as root, with root's deploy key; everything that runs Dagda's own code runs as
# the dagda user.
set -euo pipefail

# Wrapped in a function so bash reads the whole file before git can change it.
main() {
  cd /opt/dagda
  if [[ -f /etc/dagda-deploy.env ]]; then
    set -a; source /etc/dagda-deploy.env; set +a
  fi
  local branch="${DAGDA_DEPLOY_BRANCH:-live}"

  if [[ "${1:-}" != "--pulled" ]]; then
    git fetch --quiet origin "$branch"
    if [[ "$(git rev-parse --abbrev-ref HEAD)" == "$branch" ]]; then
      git merge --ff-only --quiet FETCH_HEAD
    else
      git checkout --quiet -B "$branch" FETCH_HEAD   # first switch, e.g. from main
    fi
    echo "Now at $(git log -1 --format='%h %s')"
    # Carry on with the version of this script that was just pulled.
    exec bash deploy/update.sh --pulled
  fi

  sudo -u dagda uv sync --no-dev --frozen
  sudo -u dagda .venv/bin/python manage.py migrate --noinput
  sudo -u dagda .venv/bin/python manage.py createcachetable
  sudo -u dagda .venv/bin/python manage.py collectstatic --noinput
  install -m 644 deploy/dagda-web.service deploy/dagda-worker.service \
    deploy/dagda-alerts.service deploy/dagda-alerts.timer \
    deploy/dagda-hook.service deploy/dagda-deploy.service deploy/dagda-deploy.path \
    /etc/systemd/system/
  systemctl daemon-reload
  systemctl enable --now dagda-alerts.timer
  systemctl restart dagda-web dagda-worker
  if [[ -f /etc/dagda-deploy.env ]]; then
    systemctl enable --now dagda-deploy.path
    systemctl enable dagda-hook
    systemctl restart dagda-hook
  fi
  systemctl --no-pager --lines=0 status dagda-web dagda-worker
}

main "$@"

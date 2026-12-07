#!/usr/bin/env bash
# Run as root by dagda-deploy.service when the webhook touches its trigger file.
# Pulls the deploy branch and runs update.sh. A push that lands while a deploy is running
# changes the trigger again, so it goes round once more (up to three times).
set -uo pipefail

APP=/opt/dagda
TRIGGER="${DAGDA_HOOK_TRIGGER:-/var/lib/dagda-hook/trigger}"

notify_failure() {
  # Reuses Dagda's ntfy settings from .env. Failures only: a good deploy stays quiet.
  local url topic
  url=$(sed -n 's/^NTFY_URL=//p' "$APP/.env" | tail -1)
  topic=$(sed -n 's/^NTFY_TOPIC=//p' "$APP/.env" | tail -1)
  [[ -n "$url" && -n "$topic" ]] || return 0
  curl -fsS -m 10 -H "Title: Dagda deploy failed" -H "Tags: warning" \
    -d "$1 See: journalctl -u dagda-deploy" "${url%/}/$topic" >/dev/null || true
}

for round in 1 2 3; do
  seen=$(cat "$TRIGGER" 2>/dev/null || true)
  echo "Deploy round $round"
  if ! bash "$APP/deploy/update.sh"; then
    notify_failure "Updating morrigan from ${DAGDA_DEPLOY_BRANCH:-live} failed."
    exit 1
  fi
  [[ "$(cat "$TRIGGER" 2>/dev/null || true)" == "$seen" ]] && exit 0
  echo "Another push arrived during the deploy; going again."
done

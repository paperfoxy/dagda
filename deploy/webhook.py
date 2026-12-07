#!/usr/bin/env python3
"""Deploy webhook for the live VM.

Listens for push webhooks from Gitea (or GitHub), checks the HMAC-SHA256 signature
against DAGDA_HOOK_SECRET, and on a push to DAGDA_DEPLOY_BRANCH (default "live") touches
a trigger file. dagda-deploy.path sees the file change and starts dagda-deploy.service,
which pulls and runs update.sh as root.

This process never runs git, never sees the deploy key and can't restart anything: all it
can do is write that one file. It uses only the standard library and runs on the system
python3 as the unprivileged dagda-hook user (see dagda-hook.service).

Settings (from /etc/dagda-deploy.env):
  DAGDA_HOOK_SECRET    the webhook secret set in Gitea (required, 32+ characters)
  DAGDA_DEPLOY_BRANCH  branch that deploys (default: live)
  DAGDA_HOOK_PORT      port to listen on (default: 9000)
  DAGDA_HOOK_TRIGGER   trigger file (default: /var/lib/dagda-hook/trigger)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PATH = "/hooks/deploy"
MAX_BODY = 1024 * 1024  # Gitea push payloads are a few KB; anything this big is not one.

log = logging.getLogger("dagda-hook")


def signature_ok(secret: bytes, body: bytes, headers) -> bool:
    """True if the body carries a valid signature in Gitea's or GitHub's header."""
    expected = hmac.new(secret, body, hashlib.sha256).hexdigest().encode()
    gitea = headers.get("X-Gitea-Signature", "")
    github = headers.get("X-Hub-Signature-256", "").removeprefix("sha256=")
    sent = [s.strip().lower().encode("utf-8", "replace") for s in (gitea, github) if s]
    return any(hmac.compare_digest(s, expected) for s in sent)


def pushed_ref(body: bytes) -> str | None:
    try:
        ref = json.loads(body).get("ref")
    except (ValueError, AttributeError):
        return None
    return ref if isinstance(ref, str) else None


def decide(secret: bytes, branch: str, body: bytes, headers) -> tuple[int, str]:
    """Return (status, reason). Status 202 means: deploy."""
    if not signature_ok(secret, body, headers):
        return 403, "bad signature"
    event = headers.get("X-Gitea-Event") or headers.get("X-GitHub-Event") or ""
    if event == "ping":
        return 200, "pong"
    if event and event != "push":
        return 200, f"ignored {event} event"
    ref = pushed_ref(body)
    if ref != f"refs/heads/{branch}":
        return 200, f"ignored push to {ref}"
    return 202, f"deploying {branch}"


def make_handler(secret: bytes, branch: str, trigger: Path):
    class Handler(BaseHTTPRequestHandler):
        server_version = "dagda-hook"
        timeout = 10  # seconds a client may take to send its request
        sys_version = ""

        def _reply(self, status: int, text: str) -> None:
            data = (text + "\n").encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            self._reply(405, "POST only")

        def do_POST(self):  # noqa: N802
            if self.path.split("?", 1)[0] != PATH:
                return self._reply(404, "not found")
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self._reply(411, "length required")
            if length < 0 or length > MAX_BODY:
                return self._reply(413, "too large")
            body = self.rfile.read(length)
            status, reason = decide(secret, branch, body, self.headers)
            if status == 202:
                trigger.write_text(f"{time.time()}\n")
            log.info("%s %s: %s", self.client_address[0], status, reason)
            self._reply(status, reason)

        def log_message(self, fmt, *args):  # keep systemd's journal to our own lines
            pass

    return Handler


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    secret = os.environ.get("DAGDA_HOOK_SECRET", "")
    if len(secret) < 32:
        log.error("DAGDA_HOOK_SECRET is missing or shorter than 32 characters")
        return 1
    branch = os.environ.get("DAGDA_DEPLOY_BRANCH", "live")
    port = int(os.environ.get("DAGDA_HOOK_PORT", "9000"))
    trigger = Path(os.environ.get("DAGDA_HOOK_TRIGGER", "/var/lib/dagda-hook/trigger"))
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(secret.encode(), branch, trigger))
    log.info("Listening on :%s%s for pushes to %s", port, PATH, branch)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())

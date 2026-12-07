"""The live VM's deploy webhook (deploy/webhook.py): signatures, branch filter, trigger."""

import hashlib
import hmac
import importlib.util
import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "deploy_webhook", Path(__file__).parent.parent / "deploy" / "webhook.py"
)
webhook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(webhook)

SECRET = b"s" * 64


def sign(body: bytes, secret: bytes = SECRET) -> str:
    return hmac.new(secret, body, hashlib.sha256).hexdigest()


def push(ref: str) -> bytes:
    return json.dumps({"ref": ref, "after": "abc"}).encode()


def test_gitea_push_to_live_deploys():
    body = push("refs/heads/live")
    headers = {"X-Gitea-Event": "push", "X-Gitea-Signature": sign(body)}
    assert webhook.decide(SECRET, "live", body, headers)[0] == 202


def test_github_signature_is_accepted():
    body = push("refs/heads/live")
    headers = {"X-GitHub-Event": "push", "X-Hub-Signature-256": "sha256=" + sign(body)}
    assert webhook.decide(SECRET, "live", body, headers)[0] == 202


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Gitea-Signature": ""},
        {"X-Gitea-Signature": "0" * 64},
        {"X-Gitea-Signature": "wrong-secret"},
    ],
)
def test_bad_or_missing_signature_is_refused(headers):
    body = push("refs/heads/live")
    if headers.get("X-Gitea-Signature") == "wrong-secret":
        headers = {"X-Gitea-Signature": sign(body, b"x" * 64)}
    assert webhook.decide(SECRET, "live", body, headers)[0] == 403


def test_tampered_body_is_refused():
    body = push("refs/heads/main")
    headers = {"X-Gitea-Signature": sign(body)}
    assert webhook.decide(SECRET, "live", push("refs/heads/live"), headers)[0] == 403


def test_other_branches_tags_and_events_are_ignored():
    for ref in ("refs/heads/main", "refs/tags/live", "refs/heads/live2"):
        body = push(ref)
        assert webhook.decide(SECRET, "live", body, {"X-Gitea-Signature": sign(body)})[0] == 200
    body = push("refs/heads/live")
    headers = {"X-Gitea-Event": "issues", "X-Gitea-Signature": sign(body)}
    assert webhook.decide(SECRET, "live", body, headers)[0] == 200
    body = b"not json"
    assert webhook.decide(SECRET, "live", body, {"X-Gitea-Signature": sign(body)})[0] == 200


def test_server_touches_trigger_only_for_a_signed_push(tmp_path):
    trigger = tmp_path / "trigger"
    server = ThreadingHTTPServer(("127.0.0.1", 0), webhook.make_handler(SECRET, "live", trigger))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"

    def post(path, body, headers):
        req = urllib.request.Request(url + path, data=body, headers=headers, method="POST")
        try:
            return urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code

    try:
        body = push("refs/heads/live")
        assert post("/hooks/deploy", body, {"X-Gitea-Signature": "0" * 64}) == 403
        assert post("/elsewhere", body, {"X-Gitea-Signature": sign(body)}) == 404
        assert not trigger.exists()
        assert post("/hooks/deploy", body, {"X-Gitea-Signature": sign(body)}) == 202
        assert trigger.exists()
    finally:
        server.shutdown()

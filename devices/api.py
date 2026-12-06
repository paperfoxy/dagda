"""The device API (Phase 5): small JSON in and out, one token per device.

    GET  /api/                 who am I, and what may I do
    POST /api/entries          {"text": "..."}: read by brigit, like the log box
    GET  /api/entries/<id>     how that entry is getting on
    POST /api/quick/<action>   {...args}: straight into a tracker, no LLM

Send the token as `Authorization: Bearer dgd_...`. This is the one path Pangolin lets
through without its own sign-in, so every view here checks the token first.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from functools import wraps

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_not_required
from django.db import transaction
from django.http import HttpRequest, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST
from pydantic import ValidationError

from agent.contract import ToolContext
from agent.registry import quick_actions
from dagda.security import hit
from devices.models import Device
from journal import queue
from journal.models import Entry

MAX_TEXT = 2000
MAX_BODY = 16 * 1024


def _error(status: int, message: str) -> JsonResponse:
    return JsonResponse({"ok": False, "error": message}, status=status)


def _owner():
    """Dagda is single-user: device entries belong to the first superuser."""
    users = get_user_model().objects
    return users.filter(is_superuser=True).order_by("id").first() or users.order_by("id").first()


def device_api(view: Callable) -> Callable:
    """Token check, per-device rate limit, and JSON errors for every API view."""

    @csrf_exempt
    @login_not_required
    @wraps(view)
    def wrapped(request: HttpRequest, *args, **kwargs):
        header = request.headers.get("Authorization", "")
        scheme, _, token = header.partition(" ")
        device = Device.from_token(token.strip()) if scheme.lower() == "bearer" else None
        if device is None:
            response = _error(401, "Missing or unknown token.")
            response["WWW-Authenticate"] = 'Bearer realm="dagda"'
            return response
        if not hit(f"api:{device.pk}", settings.API_RATE_PER_MINUTE, 60):
            return _error(429, "Too many requests from this device; wait a minute.")
        device.touch()
        request.device = device
        return view(request, *args, **kwargs)

    return wrapped


def _json_body(request: HttpRequest) -> dict:
    if len(request.body) > MAX_BODY:
        raise ValueError("The request body is too large.")
    if not request.body.strip():
        return {}
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("The body is not valid JSON.") from exc
    if not isinstance(data, dict):
        raise ValueError("The body must be a JSON object.")
    return data


def _entry_url(request: HttpRequest, entry: Entry) -> str:
    return request.build_absolute_uri(entry.get_absolute_url())


@device_api
@require_GET
def whoami(request: HttpRequest) -> JsonResponse:
    device: Device = request.device
    actions = quick_actions()
    return JsonResponse(
        {
            "ok": True,
            "device": device.name,
            "entries": device.allow_entries,
            "actions": [
                {
                    "name": name,
                    "description": action.description,
                    "args": action.args.model_json_schema(),
                }
                for name, (_tracker, action) in actions.items()
                if device.may_run(name)
            ],
        }
    )


@device_api
@require_POST
def post_entry(request: HttpRequest) -> JsonResponse:
    device: Device = request.device
    if not device.allow_entries:
        return _error(403, "This device may not send entries.")
    try:
        data = _json_body(request)
    except ValueError as exc:
        return _error(400, str(exc))
    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        return _error(400, 'Send {"text": "what you did"}.')
    if len(text) > MAX_TEXT:
        return _error(400, f"The text is longer than {MAX_TEXT} characters.")
    entry = queue.enqueue_entry(text.strip(), source=Entry.Source.API, user=_owner(), device=device)
    return JsonResponse(
        {"ok": True, "entry": entry.pk, "status": entry.status, "url": _entry_url(request, entry)},
        status=202,
    )


@device_api
@require_GET
def entry_status(request: HttpRequest, pk: int) -> JsonResponse:
    """How an entry this device sent is getting on, and what it added so far."""
    entry = Entry.objects.prefetch_related("jobs").filter(pk=pk, device=request.device).first()
    if entry is None:
        return _error(404, "No entry with that id from this device.")
    questions = [c.question for c in queue.open_questions().filter(job__entry=entry)]
    records = [r.label for _t, rs in queue.entry_records(entry) for r in rs]
    return JsonResponse(
        {
            "ok": True,
            "entry": entry.pk,
            "status": entry.status,
            "records": records,
            "questions": questions,
            "url": _entry_url(request, entry),
        }
    )


@device_api
@require_POST
def run_quick(request: HttpRequest, action: str) -> JsonResponse:
    device: Device = request.device
    found = quick_actions().get(action)
    if found is None:
        return _error(404, f"No quick action called {action!r}.")
    if not device.may_run(action):
        return _error(403, f"This device may not run {action}.")
    _tracker, quick = found
    try:
        args = quick.args.model_validate(_json_body(request))
    except ValueError as exc:  # ValidationError is a ValueError
        if isinstance(exc, ValidationError):
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first["loc"]) or "body"
            return _error(400, f"{where}: {first['msg']}")
        return _error(400, str(exc))
    with transaction.atomic():
        entry = Entry.objects.create(
            text=f"{action} {json.dumps(args.model_dump(exclude_none=True), ensure_ascii=False)}",
            source=Entry.Source.QUICK,
            user=_owner(),
            device=device,
        )
        ctx = ToolContext(now=timezone.localtime(), entry=entry)
        try:
            result = quick.handler(ctx, args)
        except ValueError as exc:
            result = None
            message = str(exc)
        if result is None or not result.ok:
            transaction.set_rollback(True)
            return _error(400, message if result is None else result.message)
        # What people read in history: what it did, not the raw call (the device shows as a tag).
        entry.text = result.message[:500]
        entry.save(update_fields=["text"])
    return JsonResponse(
        {"ok": True, "message": result.message, "entry": entry.pk, **result.data}, status=201
    )

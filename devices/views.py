"""The Devices section of Settings: make and revoke API tokens."""

from __future__ import annotations

import json

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from agent.registry import quick_actions
from devices.models import Device

NEW_TOKEN = "devices:new-token"  # session key: shown once on the next Settings page


def context(request: HttpRequest) -> dict:
    new = request.session.pop(NEW_TOKEN, None)
    actions = quick_actions()
    return {
        "devices": list(Device.objects.active()),
        "quick_actions": [
            {
                "name": name,
                "action": action,
                "tracker": tracker,
                "example_json": json.dumps(action.example, ensure_ascii=False),
            }
            for name, (tracker, action) in actions.items()
        ],
        "new_device": new,
        "api_base": request.build_absolute_uri("/api/"),
    }


@require_POST
def create(request: HttpRequest) -> HttpResponse:
    name = request.POST.get("name", "").strip()[:60]
    if not name:
        messages.error(request, "Give the device a name, like “Phone” or “Water button”.")
        return redirect("settings_section", "devices")
    known = quick_actions()
    actions = [a for a in request.POST.getlist("actions") if a in known]
    allow_entries = request.POST.get("allow_entries") == "on"
    allow_health = request.POST.get("allow_health") == "on"
    if not allow_entries and not allow_health and not actions:
        messages.error(
            request, "Let the device send entries, health data or at least one quick action."
        )
        return redirect("settings_section", "devices")
    device, token = Device.create_with_token(
        name, allow_entries=allow_entries, allow_health=allow_health, actions=actions
    )
    request.session[NEW_TOKEN] = {"id": device.pk, "name": device.name, "token": token}
    messages.success(request, f"Added {device.name}. Copy its token now; it won't show again.")
    return redirect("settings_section", "devices")


@require_POST
def revoke(request: HttpRequest, pk: int) -> HttpResponse:
    device = get_object_or_404(Device.objects.active(), pk=pk)
    device.revoke()
    messages.success(request, f"Revoked {device.name}'s token.")
    return redirect("settings_section", "devices")

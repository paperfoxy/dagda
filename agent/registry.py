"""Tracker registry: trackers register explicitly and loudly."""

from __future__ import annotations

import re
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from agent.contract import AlertType, HealthType, QuickAction, Tool, Tracker
from agent.schema import compact_schema

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
SEPARATOR = "__"


class Registry:
    def __init__(self) -> None:
        self._trackers: dict[str, Tracker] = {}

    def register(self, tracker: Tracker) -> None:
        slug = tracker.slug
        if not NAME_RE.match(slug or ""):
            raise ImproperlyConfigured(f"Tracker slug {slug!r} must match {NAME_RE.pattern}.")
        if slug in self._trackers:
            raise ImproperlyConfigured(f"Tracker {slug!r} is registered twice.")
        if not tracker.description:
            raise ImproperlyConfigured(f"Tracker {slug!r} needs a description.")
        seen: set[str] = set()
        for tool in tracker.tools():
            if not NAME_RE.match(tool.name) or SEPARATOR in tool.name:
                raise ImproperlyConfigured(f"Tool name {tool.name!r} in {slug!r} is not valid.")
            if tool.name in seen:
                raise ImproperlyConfigured(f"Tool {tool.name!r} appears twice in {slug!r}.")
            if not tool.description:
                raise ImproperlyConfigured(f"Tool {slug}.{tool.name} needs a description.")
            tool.args.model_json_schema()  # fails loudly on a broken schema
            seen.add(tool.name)
        for group, items in (
            ("Quick action", tracker.quick_actions()),
            ("Alert type", tracker.alert_types()),
        ):
            names: set[str] = set()
            for item in items:
                name = item.name if isinstance(item, QuickAction) else item.key
                if not NAME_RE.match(name or "") or name in names:
                    raise ImproperlyConfigured(f"{group} {name!r} in {slug!r} is not valid.")
                names.add(name)
        self._trackers[slug] = tracker

    def all(self) -> list[Tracker]:
        return list(self._trackers.values())

    def enabled(self) -> list[Tracker]:
        wanted = getattr(settings, "DAGDA_TRACKERS", None)
        trackers = self.all()
        if wanted is None:
            return trackers
        return [t for t in trackers if t.slug in wanted or t.always_on]

    def get(self, slug: str) -> Tracker | None:
        tracker = self._trackers.get(slug)
        if tracker is None or tracker not in self.enabled():
            return None
        return tracker

    def is_read(self, slug: str, name: str) -> bool:
        """Whether a tracker's tool only looks things up."""
        tracker = self._trackers.get(slug)
        return tracker is not None and any(
            t.name == name and t.kind == "read" for t in tracker.tools()
        )

    def owner(self, name: str, slugs) -> str:
        """Which of these trackers has this tool ("" if none does). Tool names are
        different in every tracker (tests/test_whole.py checks)."""
        for slug in slugs:
            tracker = self.get(slug)
            if tracker is not None and any(t.name == name for t in tracker.tools()):
                return slug
        return ""

    def tools_for(self, slug: str, mode: str) -> list[Tool]:
        tracker = self.get(slug)
        if tracker is None:
            return []
        kinds = {"write", "read"} if mode == "change" else {"read"}
        return [tool for tool in tracker.tools() if tool.kind in kinds]

    def tool_specs(self, slug: str, mode: str) -> list[dict[str, Any]]:
        """OpenAI-style tool definitions. A task only ever gets one tracker's tools,
        so they keep their plain names, the same ones the prompts use."""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": compact_schema(tool.args),
                },
            }
            for tool in self.tools_for(slug, mode)
        ]

    def resolve(self, slug: str, mode: str, name: str) -> Tool | None:
        """Find a tool by name, only among the tools this task was given."""
        for tool in self.tools_for(slug, mode):
            if tool.name == name:
                return tool
        return None


registry = Registry()


def quick_actions() -> dict[str, tuple[Tracker, QuickAction]]:
    """Every enabled tracker's quick actions, by full name ("meals.log")."""
    return {
        f"{tracker.slug}.{action.name}": (tracker, action)
        for tracker in registry.enabled()
        for action in tracker.quick_actions()
    }


def tracker_alert_types() -> list[tuple[Tracker, AlertType]]:
    return [(t, a) for t in registry.enabled() for a in t.alert_types()]


def health_types() -> dict[str, list[tuple[Tracker, HealthType]]]:
    """Every enabled tracker's Health Connect record kinds, by payload key ("sleep"), in
    tracker order (weight comes before body_fat, which joins a weigh-in). A key can have
    more than one taker: watch sessions ("exercise") go to Gym or Out and about by type,
    and each takes only its own."""
    found: dict[str, list[tuple[Tracker, HealthType]]] = {}
    for tracker in registry.enabled():
        for kind in tracker.health_types():
            found.setdefault(kind.key, []).append((tracker, kind))
    return found

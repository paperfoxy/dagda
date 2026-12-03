"""Tracker registry: trackers register explicitly and loudly."""

from __future__ import annotations

import re
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from agent.contract import Tool, Tracker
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
        self._trackers[slug] = tracker

    def unregister(self, slug: str) -> None:
        self._trackers.pop(slug, None)

    # --- lookups --------------------------------------------------------------

    def all(self) -> list[Tracker]:
        return list(self._trackers.values())

    def enabled(self) -> list[Tracker]:
        wanted = getattr(settings, "DAGDA_TRACKERS", None)
        trackers = self.all()
        if wanted is None:
            return trackers
        return [t for t in trackers if t.slug in wanted]

    def get(self, slug: str) -> Tracker | None:
        tracker = self._trackers.get(slug)
        if tracker is None or tracker not in self.enabled():
            return None
        return tracker

    def tools_for(self, slug: str, mode: str) -> list[Tool]:
        tracker = self.get(slug)
        if tracker is None:
            return []
        # "log" is the old name for "change", kept for jobs saved before the rename.
        kinds = {"write", "read"} if mode in ("change", "log") else {"read"}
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

    def resolve(self, slug: str, mode: str, full_name: str) -> Tool | None:
        """Find a tool by name, only among the tools this task was given. Also
        accepts the older "slug__name" form found in saved conversations."""
        prefix, sep, rest = full_name.partition(SEPARATOR)
        if sep:
            if prefix != slug:
                return None
            name = rest
        else:
            name = full_name
        for tool in self.tools_for(slug, mode):
            if tool.name == name:
                return tool
        return None


registry = Registry()

"""Talking to the LLM.

`LLMClient` is the only interface the rest of Dagda uses. `LlamaCppClient`
talks to llama.cpp's OpenAI-style server; `ScriptedLLM` plays back canned
replies for tests.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Protocol

import requests
from django.conf import settings
from django.utils.module_loading import import_string

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """The model or server returned something unusable. Not worth retrying blindly."""


class LLMUnavailable(LLMError):
    """The server could not be reached, timed out or is overloaded. Retry later."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str  # raw JSON text, exactly as the model produced it

    def as_message_part(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass
class AssistantMessage:
    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)

    def as_message(self) -> dict[str, Any]:
        message: dict[str, Any] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            message["tool_calls"] = [call.as_message_part() for call in self.tool_calls]
        return message


class LLMClient(Protocol):
    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, thinking: bool
    ) -> AssistantMessage: ...

    def structured(
        self, messages: list[dict[str, Any]], schema: dict[str, Any], *, thinking: bool
    ) -> str: ...


class LlamaCppClient:
    def __init__(self, base_url: str, model: str = "", timeout: float = 120) -> None:
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.timeout = timeout

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.model:
            payload["model"] = self.model
        try:
            response = requests.post(self.url, json=payload, timeout=self.timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise LLMUnavailable(f"Could not reach {self.url}: {exc}") from exc
        if response.status_code in (429, 502, 503, 504):
            raise LLMUnavailable(f"LLM server busy or down (HTTP {response.status_code}).")
        if response.status_code >= 400:
            raise LLMError(f"LLM server error HTTP {response.status_code}: {response.text[:500]}")
        try:
            return response.json()
        except ValueError as exc:
            raise LLMError("LLM server returned invalid JSON.") from exc

    @staticmethod
    def _message(data: dict[str, Any]) -> dict[str, Any]:
        try:
            return data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected response shape: {str(data)[:300]}") from exc

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, thinking: bool
    ) -> AssistantMessage:
        payload: dict[str, Any] = {
            "messages": messages,
            "temperature": 0.2,
            "chat_template_kwargs": {"enable_thinking": thinking},
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        message = self._message(self._post(payload))
        calls = [
            ToolCall(
                id=call.get("id") or f"call_{uuid.uuid4().hex[:12]}",
                name=call["function"]["name"],
                arguments=call["function"].get("arguments") or "{}",
            )
            for call in message.get("tool_calls") or []
        ]
        return AssistantMessage(content=message.get("content") or "", tool_calls=calls)

    def structured(
        self, messages: list[dict[str, Any]], schema: dict[str, Any], *, thinking: bool
    ) -> str:
        payload = {
            "messages": messages,
            "temperature": 0.1,
            "chat_template_kwargs": {"enable_thinking": thinking},
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "result", "schema": schema, "strict": True},
            },
        }
        return self._message(self._post(payload)).get("content") or ""


class ScriptedLLM:
    """Plays back replies in order. Each reply is an AssistantMessage, a string
    (for `structured`), an exception to raise, or a callable taking the messages."""

    Reply = AssistantMessage | str | Exception | Callable[[list[dict[str, Any]]], Any]

    def __init__(self, replies: Iterable[Reply] = ()) -> None:
        self.replies: list[ScriptedLLM.Reply] = list(replies)
        self.calls: list[dict[str, Any]] = []

    def _next(self, kind: str, messages: list[dict[str, Any]], extra: Any) -> Any:
        self.calls.append({"kind": kind, "messages": json.loads(json.dumps(messages)), **extra})
        if not self.replies:
            raise AssertionError(f"ScriptedLLM ran out of replies on a {kind} call.")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if callable(reply) and not isinstance(reply, AssistantMessage):
            reply = reply(messages)
        return reply

    def chat(self, messages, tools, *, thinking):
        reply = self._next("chat", messages, {"tools": tools, "thinking": thinking})
        if isinstance(reply, str):
            return AssistantMessage(content=reply)
        return reply

    def structured(self, messages, schema, *, thinking):
        reply = self._next("structured", messages, {"schema": schema, "thinking": thinking})
        if not isinstance(reply, str):
            reply = json.dumps(reply)
        return reply


def call(tool_name: str, /, **arguments: Any) -> ToolCall:
    """Test helper: a tool call with JSON-encoded arguments."""
    return ToolCall(
        id=f"call_{uuid.uuid4().hex[:8]}", name=tool_name, arguments=json.dumps(arguments)
    )


def get_client() -> LLMClient:
    factory = getattr(settings, "DAGDA_LLM_CLIENT", "")
    if factory:
        return import_string(factory)()
    return LlamaCppClient(settings.LLM_BASE_URL, settings.LLM_MODEL, settings.LLM_TIMEOUT_S)

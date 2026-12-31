"""Talking to the LLM.

`LLMClient` is the only interface the rest of Dagda uses. `LlamaCppClient`
talks to llama.cpp's OpenAI-style server; `ScriptedLLM` plays back canned
replies for tests.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.client import HTTPException
from typing import Any, Protocol
from urllib.parse import urlsplit

from django.conf import settings
from django.utils.module_loading import import_string
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.exceptions import HTTPError as Urllib3Error

logger = logging.getLogger(__name__)


# brigit reads about 12 tokens a second, so a whole conversation it has forgotten (after a
# restart) can take the best part of an hour. Every other call only reads what is new.
CONVERSATION_TIMEOUT_S = 90 * 60


class LLMError(Exception):
    """The model or server returned something unusable. Not worth retrying blindly."""


class LLMUnavailable(LLMError):
    """The server could not be reached, timed out or is overloaded. Retry later."""


class Cancelled(Exception):
    """The person cancelled the entry while brigit was working on it."""


class ShuttingDown(Exception):
    """The worker is stopping (SIGTERM from systemd, Ctrl+C): the call was dropped and its
    job goes back in the queue for the next worker."""


# Set by the worker when it is told to stop. A call in flight hangs up within a second,
# so a restart never leaves a job held by a dead worker.
SHUTDOWN = threading.Event()


# How often a call in flight checks whether its entry was cancelled.
STOP_POLL_S = 1.0
_watch = threading.local()


@contextmanager
def stop_when(check: Callable[[], bool]) -> Iterator[None]:
    """While inside, a call to brigit checks `check()` every STOP_POLL_S seconds and
    hangs up as soon as it is true. Closing the connection is how llama.cpp is told
    to stop: it drops the request and frees the slot for the next job."""
    previous = getattr(_watch, "check", None)
    _watch.check = check
    try:
        yield
    finally:
        _watch.check = previous


def _hang_up(conn: HTTPConnection) -> None:
    sock = getattr(conn, "sock", None)
    try:
        if sock is not None:
            sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    conn.close()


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


def _thinking_fields(thinking: bool) -> dict[str, Any]:
    """Both ways llama.cpp takes the thinking switch: the chat template's own
    enable_thinking, and the standard reasoning_effort ("none" turns it off),
    which newer builds read even when a template names the switch differently."""
    fields: dict[str, Any] = {"chat_template_kwargs": {"enable_thinking": thinking}}
    if not thinking:
        fields["reasoning_effort"] = "none"
    return fields


class LlamaCppClient:
    def __init__(self, base_url: str, model: str = "", timeout: float = 120) -> None:
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.timeout = timeout
        self.last_response: dict[str, Any] | None = None  # raw JSON of the last reply

    def up(self) -> bool:
        """Whether it is running with its model loaded (llama-server says 503 until then)."""
        parts = urlsplit(self.url)
        cls = HTTPSConnection if parts.scheme == "https" else HTTPConnection
        conn = cls(parts.hostname or "localhost", parts.port, timeout=5)
        try:
            conn.request("GET", parts.path.removesuffix("/chat/completions") + "/health")
            return conn.getresponse().status < 500
        except (OSError, HTTPException, Urllib3Error):
            return False
        finally:
            conn.close()

    def _send(self, body: bytes) -> tuple[int, bytes]:
        """POST to the server and return (status, body). Inside stop_when(), the request
        runs on a helper thread while this one watches for a cancel and hangs up."""
        parts = urlsplit(self.url)
        cls = HTTPSConnection if parts.scheme == "https" else HTTPConnection
        conn = cls(parts.hostname or "localhost", parts.port, timeout=self.timeout)
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        box: dict[str, Any] = {}

        def go() -> None:
            try:
                conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
                response = conn.getresponse()
                box["reply"] = (response.status, response.data)
            except BaseException as exc:  # handed to the calling thread
                box["error"] = exc

        if SHUTDOWN.is_set():
            raise ShuttingDown("The worker is stopping.")
        check = getattr(_watch, "check", None)
        try:
            thread = threading.Thread(target=go, name="llm-call", daemon=True)
            thread.start()
            while thread.is_alive():
                thread.join(STOP_POLL_S)
                if not thread.is_alive():
                    break
                if SHUTDOWN.is_set():
                    _hang_up(conn)
                    thread.join(5)
                    raise ShuttingDown("The worker stopped while brigit was working.")
                if check is not None and check():
                    _hang_up(conn)
                    thread.join(5)
                    raise Cancelled("Cancelled while brigit was working.")
        finally:
            conn.close()
        if "error" in box:
            raise box["error"]
        return box["reply"]

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.last_response = None
        if self.model:
            payload["model"] = self.model
        try:
            status, raw = self._send(json.dumps(payload).encode())
        except (Cancelled, ShuttingDown):
            raise
        except (OSError, HTTPException, Urllib3Error) as exc:  # refused, reset, timed out
            raise LLMUnavailable(f"Could not reach {self.url}: {exc}") from exc
        text = raw.decode("utf-8", "replace")
        if status in (429, 502, 503, 504):
            raise LLMUnavailable(f"LLM server busy or down (HTTP {status}).")
        if status >= 400:
            raise LLMError(f"LLM server error HTTP {status}: {text[:500]}")
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise LLMError("LLM server returned invalid JSON.") from exc
        self.last_response = data
        return data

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
            **_thinking_fields(thinking),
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
            **_thinking_fields(thinking),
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


class RecordingClient:
    """Wraps a client and saves every request and reply as an LLMCallLog."""

    def __init__(self, client: LLMClient, job) -> None:
        self.client = client
        self.job = job
        self.earlier = 0  # messages that were in the conversation before this task

    def chat(self, messages, tools, *, thinking):
        request = {"messages": messages, "tools": tools, "thinking": thinking}
        if self.earlier:  # the same rules, tools and messages every time: don't save them again
            request |= {"messages": messages[self.earlier :], "earlier_messages": self.earlier}
            request["tools"] = []
        return self._record(
            "chat", request, lambda: self.client.chat(messages, tools, thinking=thinking)
        )

    def structured(self, messages, schema, *, thinking):
        request = {"messages": messages, "schema": schema, "thinking": thinking}
        return self._record(
            "structured",
            request,
            lambda: self.client.structured(messages, schema, thinking=thinking),
        )

    def _record(self, kind: str, request: dict[str, Any], send: Callable[[], Any]) -> Any:
        from journal.models import LLMCallLog

        started = time.monotonic()
        log = LLMCallLog(job=self.job, kind=kind, request=json.loads(json.dumps(request)))
        try:
            reply = send()
        except Cancelled:
            log.content = "Cancelled: Dagda hung up on this call."
            raise
        except ShuttingDown:
            log.content = "The worker stopped: Dagda hung up and put the job back in the queue."
            raise
        except Exception as exc:
            log.error = f"{type(exc).__name__}: {exc}"
            raise
        else:
            if isinstance(reply, AssistantMessage):
                log.content = reply.content
                log.tool_calls = [c.as_message_part() for c in reply.tool_calls]
            else:
                log.content = str(reply)
            return reply
        finally:
            log.duration_ms = int((time.monotonic() - started) * 1000)
            raw = getattr(self.client, "last_response", None)
            if raw is not None:
                log.response = raw
                message = (raw.get("choices") or [{}])[0].get("message") or {}
                log.reasoning = message.get("reasoning_content") or ""
                usage = raw.get("usage") or {}
                log.prompt_tokens = usage.get("prompt_tokens")
                log.completion_tokens = usage.get("completion_tokens")
            try:
                log.save()
            except Exception:  # logging must never break a job
                logger.exception("Could not save the LLM call log")


class CancelWatch:
    """Wraps a client so a cancelled entry stops its job: checked before each call,
    while it runs (by hanging up on brigit) and once it returns, so nothing the
    model asked for after the cancel gets written."""

    def __init__(self, client: LLMClient, cancelled: Callable[[], bool]) -> None:
        self.client = client
        self.cancelled = cancelled

    def chat(self, messages, tools, *, thinking):
        return self._guard(lambda: self.client.chat(messages, tools, thinking=thinking))

    def structured(self, messages, schema, *, thinking):
        return self._guard(lambda: self.client.structured(messages, schema, thinking=thinking))

    def _guard(self, send: Callable[[], Any]) -> Any:
        if self.cancelled():
            raise Cancelled("Cancelled before brigit started.")
        with stop_when(self.cancelled):
            reply = send()
        if self.cancelled():
            raise Cancelled("Cancelled while brigit was working.")
        return reply


class ReplyWatch:
    """Wraps a client to say when brigit answered, with anything at all: a job can end
    without asking it, so that alone doesn't mean it is back."""

    def __init__(self, client: LLMClient, answered: Callable[[], None]) -> None:
        self.client = client
        self.answered = answered

    @property
    def last_response(self) -> dict[str, Any] | None:
        return getattr(self.client, "last_response", None)  # the call log keeps it

    def chat(self, messages, tools, *, thinking):
        return self._heard(lambda: self.client.chat(messages, tools, thinking=thinking))

    def structured(self, messages, schema, *, thinking):
        return self._heard(lambda: self.client.structured(messages, schema, thinking=thinking))

    def _heard(self, send: Callable[[], Any]) -> Any:
        try:
            reply = send()
        except LLMUnavailable:
            raise
        except LLMError:  # it answered, with something unusable
            self.answered()
            raise
        self.answered()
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
    timeout = settings.LLM_TIMEOUT_S
    if settings.LLM_CONVERSATION:
        timeout = max(timeout, CONVERSATION_TIMEOUT_S)
    return LlamaCppClient(settings.LLM_BASE_URL, settings.LLM_MODEL, timeout)

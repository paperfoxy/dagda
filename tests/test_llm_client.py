import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from agent import llm
from agent.llm import Cancelled, LlamaCppClient, LLMError, LLMUnavailable


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self.body = json.dumps(payload).encode() if payload is not None else text.encode()


def _patch(monkeypatch, response=None, exc=None):
    sent = {}

    def fake_send(self, body):
        sent.update(url=self.url, json=json.loads(body), timeout=self.timeout)
        if exc:
            raise exc
        return response.status_code, response.body

    monkeypatch.setattr(LlamaCppClient, "_send", fake_send)
    return sent


def test_chat_parses_tool_calls(monkeypatch):
    payload = {
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "a1",
                            "type": "function",
                            "function": {"name": "log_workout", "arguments": '{"x": 1}'},
                        }
                    ],
                }
            }
        ]
    }
    sent = _patch(monkeypatch, FakeResponse(payload=payload))
    client = LlamaCppClient("http://brigit.lan:8080/v1/", model="qwen", timeout=9)
    reply = client.chat([{"role": "user", "content": "hi"}], [{"type": "function"}], thinking=False)
    assert sent["url"] == "http://brigit.lan:8080/v1/chat/completions"
    assert sent["json"]["model"] == "qwen"
    assert sent["json"]["chat_template_kwargs"] == {"enable_thinking": False}
    assert sent["json"]["reasoning_effort"] == "none"
    assert sent["json"]["tool_choice"] == "auto"
    assert reply.tool_calls[0].name == "log_workout"
    # Ben: brigit's own settings decide sampling, so Dagda sends none.
    assert not {"temperature", "top_p", "top_k", "min_p", "presence_penalty"} & set(sent["json"])
    assert reply.as_message()["tool_calls"][0]["function"]["arguments"] == '{"x": 1}'


def test_structured_sends_schema(monkeypatch):
    payload = {"choices": [{"message": {"content": '{"tasks": []}'}}]}
    sent = _patch(monkeypatch, FakeResponse(payload=payload))
    out = LlamaCppClient("http://x/v1").structured([], {"type": "object"}, thinking=True)
    assert json.loads(out) == {"tasks": []}
    assert sent["json"]["response_format"]["type"] == "json_schema"
    assert "model" not in sent["json"]
    # thinking on: no reasoning_effort, so the model's own default applies
    assert "reasoning_effort" not in sent["json"]
    assert "temperature" not in sent["json"]


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"exc": ConnectionRefusedError("refused")}, LLMUnavailable),
        ({"exc": TimeoutError("slow")}, LLMUnavailable),
        ({"response": FakeResponse(503, text="loading")}, LLMUnavailable),
        ({"response": FakeResponse(400, text="bad")}, LLMError),
        ({"response": FakeResponse(200)}, LLMError),
        ({"response": FakeResponse(200, payload={"nope": 1})}, LLMError),
    ],
)
def test_errors_are_classified(monkeypatch, kwargs, error):
    _patch(monkeypatch, **kwargs)
    with pytest.raises(error):
        LlamaCppClient("http://x/v1").chat([], [], thinking=False)


def test_unavailable_is_an_llm_error():
    assert issubclass(LLMUnavailable, LLMError)


def _serve(handler_cls):
    server = HTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_talks_to_a_real_server():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            reply = json.dumps(
                {"choices": [{"message": {"content": body["messages"][0]["content"]}}]}
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply.encode())

        def log_message(self, *args):
            pass

    server = _serve(Handler)
    try:
        client = LlamaCppClient(f"http://127.0.0.1:{server.server_port}/v1", timeout=5)
        assert (
            client.chat([{"role": "user", "content": "echo"}], [], thinking=False).content == "echo"
        )
        # inside stop_when too, when nothing is cancelled
        with llm.stop_when(lambda: False):
            assert (
                client.chat([{"role": "user", "content": "again"}], [], thinking=False).content
                == "again"
            )
    finally:
        server.shutdown()


def test_cancel_hangs_up_on_a_slow_call(monkeypatch):
    """brigit can take minutes; a cancel must close the connection straight away so
    llama.cpp drops the request and frees its slot."""
    monkeypatch.setattr(llm, "STOP_POLL_S", 0.05)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    closed = threading.Event()

    def brigit():  # reads the request, then never answers, like a long prompt
        conn, _ = listener.accept()
        conn.settimeout(5)
        try:
            while conn.recv(65536):
                pass
            closed.set()  # recv returned b"": Dagda hung up
        except OSError:
            closed.set()
        finally:
            conn.close()

    threading.Thread(target=brigit, daemon=True).start()
    client = LlamaCppClient(f"http://127.0.0.1:{listener.getsockname()[1]}/v1", timeout=30)
    started = time.monotonic()
    with pytest.raises(Cancelled), llm.stop_when(lambda: time.monotonic() - started > 0.3):
        client.chat([{"role": "user", "content": "slow"}], [], thinking=False)
    assert time.monotonic() - started < 3
    assert closed.wait(3)
    listener.close()

import json

import pytest
import requests

from agent.llm import LlamaCppClient, LLMError, LLMUnavailable


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _patch(monkeypatch, response=None, exc=None):
    sent = {}

    def fake_post(url, json=None, timeout=None):
        sent.update(url=url, json=json, timeout=timeout)
        if exc:
            raise exc
        return response

    monkeypatch.setattr(requests, "post", fake_post)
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
    assert "presence_penalty" not in sent["json"]


def test_presence_penalty_is_sent(monkeypatch):
    payload = {"choices": [{"message": {"content": "{}"}}]}
    sent = _patch(monkeypatch, FakeResponse(payload=payload))
    LlamaCppClient("http://x/v1", presence_penalty=1.5).structured([], {}, thinking=False)
    assert sent["json"]["presence_penalty"] == 1.5


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"exc": requests.ConnectionError("refused")}, LLMUnavailable),
        ({"exc": requests.Timeout("slow")}, LLMUnavailable),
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

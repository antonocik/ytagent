import json

import httpx
import pytest

from ytagent.llm import LLM, LLMError, parse_json_object


def test_parse_json_object_plain() -> None:
    assert parse_json_object('{"a": 1}') == {"a": 1}


def test_parse_json_object_fenced() -> None:
    text = '```json\n{"title": "x", "tags": ["a"]}\n```'
    assert parse_json_object(text)["title"] == "x"


def test_parse_json_object_with_surrounding_prose() -> None:
    assert parse_json_object('Berikut hasilnya:\n{"a": 2}\nSemoga membantu') == {"a": 2}


def test_parse_json_object_rejects_non_json() -> None:
    with pytest.raises(LLMError):
        parse_json_object("tidak ada json di sini")


def test_chat_normalises_tool_calls() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["model"] == "test-model"
        assert payload["tools"][0]["function"]["name"] == "list_calendar"
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "list_calendar",
                                        "arguments": '{"limit": 5}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    llm = LLM("http://llm.test/v1", "key", "test-model", transport=httpx.MockTransport(handler))
    reply = llm.chat(
        [{"role": "user", "content": "hi"}],
        tools=[{"type": "function", "function": {"name": "list_calendar", "parameters": {}}}],
    )
    assert reply["tool_calls"] == [{"id": "call_1", "name": "list_calendar", "arguments": '{"limit": 5}'}]


def test_chat_raises_on_http_error() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(500, json={"error": "boom"}))
    llm = LLM("http://llm.test/v1", "key", "m", transport=transport)
    with pytest.raises(LLMError):
        llm.chat([{"role": "user", "content": "hi"}])


def test_empty_api_key_is_rejected() -> None:
    with pytest.raises(LLMError):
        LLM("http://llm.test/v1", "", "m")

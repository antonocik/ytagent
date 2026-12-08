from __future__ import annotations

import base64
import json
from typing import Any

import httpx


class LLMError(RuntimeError):
    pass


def _normalise_tool_calls(raw: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    for item in raw or []:
        function = item.get("function") or {}
        calls.append(
            {
                "id": item.get("id") or f"call_{len(calls)}",
                "name": function.get("name", ""),
                "arguments": function.get("arguments") or "{}",
            }
        )
    return calls


class LLM:
    """Minimal OpenAI-compatible chat client with tool-call support."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 120.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise LLMError("LLM API key is empty; set YTAGENT_LLM_API_KEY")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self._client = httpx.Client(timeout=timeout, transport=transport)

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.7,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        try:
            response = self._client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
            )
            if response.status_code >= 400:
                raise LLMError(f"LLM request failed: HTTP {response.status_code} {response.text[:300]}")
            data = response.json()
            message = data["choices"][0]["message"]
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
            raise LLMError(f"LLM request failed: {exc}") from exc
        return {
            "role": "assistant",
            "content": message.get("content") or "",
            "tool_calls": _normalise_tool_calls(message.get("tool_calls")),
        }

    def describe_images(
        self,
        images: list[tuple[str, bytes]],
        system: str,
        user: str,
        temperature: float = 0.4,
    ) -> dict[str, Any]:
        content: list[dict[str, Any]] = [{"type": "text", "text": user}]
        for _name, data in images:
            encoded = base64.b64encode(data).decode()
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}})
        message = self.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": content}],
            temperature=temperature,
        )
        return parse_json_object(message["content"])

    def complete_json(self, system: str, user: str, temperature: float = 0.6) -> dict[str, Any]:
        message = self.chat(
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=temperature,
        )
        return parse_json_object(message["content"])


def parse_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end == -1:
        raise LLMError(f"model did not return a JSON object: {text[:200]}")
    try:
        parsed = json.loads(cleaned[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"invalid JSON from model: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LLMError("model returned JSON that is not an object")
    return parsed


def build_llm(settings: Any) -> LLM | None:
    if not settings.llm_api_key:
        return None
    return LLM(settings.llm_base_url, settings.llm_api_key, settings.llm_model)

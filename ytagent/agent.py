from __future__ import annotations

import json
from typing import Any

SYSTEM_PROMPT = """You are YTAgent, an operator for ONE YouTube channel that the user owns.

You can:
- build a recurring content calendar and draft metadata for each slot
- attach local master files to slots so the scheduler uploads and schedules them
- update metadata or publish time of the channel's own videos
- duplicate the channel's own videos to another channel the user owns, from a local master file
- propose Shorts cuts for the channel's own videos

Hard rules:
1. Only touch videos returned by list_channel_videos / channel_info for the authenticated account.
2. Never download, scrape or re-upload content you do not own. If a task needs another
   creator's video, refuse and explain.
3. The YouTube API cannot download videos. Duplication requires a local master file.
4. Publishing to the public is irreversible in practice: ask for explicit confirmation
   before setting privacy to public or scheduling a publish time in the past.
5. Prefer small steps: inspect state with list_calendar or list_channel_videos before writing.
6. Before writing hooks or titles, use the skill tools: score_hook for opening lines and
   lint_packaging for the title/thumbnail pairing. Read read_skill when you need the full playbook.
7. Answer in the user's language.

Report what you did, including video ids and publish times."""


class YouTubeAgent:
    def __init__(
        self,
        llm: Any,
        tools: Any,
        max_steps: int = 10,
        system_prompt: str = SYSTEM_PROMPT,
    ) -> None:
        self.llm = llm
        self.tools = tools
        self.max_steps = max_steps
        self.system_prompt = system_prompt

    def run(self, message: str, trace: list[dict[str, Any]] | None = None) -> str:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": message},
        ]
        for _ in range(self.max_steps):
            reply = self.llm.chat(messages, tools=self.tools.schemas())
            calls = reply.get("tool_calls") or []
            assistant: dict[str, Any] = {"role": "assistant", "content": reply.get("content") or ""}
            if calls:
                assistant["tool_calls"] = [
                    {
                        "id": call["id"],
                        "type": "function",
                        "function": {"name": call["name"], "arguments": call["arguments"]},
                    }
                    for call in calls
                ]
            messages.append(assistant)
            if not calls:
                return reply.get("content") or ""
            for call in calls:
                arguments = _load_args(call["arguments"])
                result = self.tools.call(call["name"], arguments)
                if trace is not None:
                    trace.append({"name": call["name"], "arguments": arguments, "result": result})
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "name": call["name"],
                        "content": json.dumps(result, ensure_ascii=False)[:6000],
                    }
                )
        return "Stopped: the agent reached its step limit without a final answer."


def _load_args(raw: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}

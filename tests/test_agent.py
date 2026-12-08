import json

from fakes import FakeClient, ScriptedLLM

from ytagent.agent import YouTubeAgent
from ytagent.planner import ContentPlanner
from ytagent.repurpose import Repurposer
from ytagent.scheduler import Scheduler
from ytagent.tools import Tool, ToolRegistry, build_tools


def _tool(name: str, result):
    return Tool(
        name=name,
        description="test tool",
        parameters={"type": "object", "properties": {}},
        handler=lambda args: result,
    )


def test_agent_runs_tool_then_answers() -> None:
    llm = ScriptedLLM(
        [
            {
                "content": "",
                "tool_calls": [{"id": "c1", "name": "list_calendar", "arguments": '{"limit": 5}'}],
            },
            {"content": "Selesai, kalender kosong.", "tool_calls": []},
        ]
    )
    registry = ToolRegistry([_tool("list_calendar", {"slots": []})])
    answer = YouTubeAgent(llm, registry).run("apa isi kalender?")

    assert answer == "Selesai, kalender kosong."
    assert len(llm.calls) == 2
    second_messages = llm.calls[1]["messages"]
    tool_messages = [m for m in second_messages if m["role"] == "tool"]
    assert tool_messages and tool_messages[0]["tool_call_id"] == "c1"
    assert json.loads(tool_messages[0]["content"]) == {"slots": []}


def test_agent_stops_at_step_limit() -> None:
    loop_reply = {
        "content": "",
        "tool_calls": [{"id": "c", "name": "noop", "arguments": "{}"}],
    }
    llm = ScriptedLLM([dict(loop_reply) for _ in range(3)])
    registry = ToolRegistry([_tool("noop", {"ok": True})])
    answer = YouTubeAgent(llm, registry, max_steps=3).run("loop")
    assert "step limit" in answer


def test_registry_reports_tool_errors() -> None:
    def boom(args):
        raise RuntimeError("api down")

    registry = ToolRegistry([Tool("fail", "fails", {"type": "object", "properties": {}}, boom)])
    result = registry.call("fail", {})
    assert "api down" in result["error"]
    assert registry.call("missing", {})["error"].startswith("unknown tool")


def test_tool_schemas_are_openai_shaped() -> None:
    registry = ToolRegistry([_tool("x", {})])
    schema = registry.schemas()[0]
    assert schema["type"] == "function"
    assert schema["function"]["name"] == "x"


def _build(store, backend, settings, extra_tools=None):
    planner = ContentPlanner(store, llm=None, timezone=settings.timezone)
    scheduler = Scheduler(store, planner, lambda account: FakeClient(backend, store=store))
    return build_tools(
        store=store,
        planner=planner,
        scheduler=scheduler,
        repurposer=Repurposer(llm=None),
        client_factory=lambda account: FakeClient(backend, store=store),
        settings=settings,
        extra_tools=extra_tools,
    )


def test_plan_calendar_tool_creates_slots(store, backend, settings) -> None:
    tools = _build(store, backend, settings)
    result = tools.call(
        "plan_calendar",
        {"topics": ["kopi", "teh"], "start": "2026-03-01", "days": 7, "per_week": 2},
    )
    assert result["count"] == 2
    assert len(store.list_slots()) == 2


def test_attach_source_tool_drafts_slot(store, backend, settings, video_file) -> None:
    slot_id = store.add_slot(
        __import__("datetime").datetime(2026, 3, 1, tzinfo=__import__("datetime").timezone.utc),
        "topik",
    )
    tools = _build(store, backend, settings)
    result = tools.call("attach_source", {"slot_id": slot_id, "source_file": str(video_file)})
    assert result["status"] == "drafted"
    assert store.get_slot(slot_id)["title"]


def test_update_video_tool_uses_fake_channel(store, backend, settings) -> None:
    video_id = backend.add_video("Lama")
    tools = _build(store, backend, settings)
    result = tools.call("update_video", {"video_id": video_id, "title": "Baru"})
    assert result["title"] == "Baru"


def test_duplicate_tool_requires_file(store, backend, settings, tmp_path) -> None:
    video_id = backend.add_video("Lama")
    tools = _build(store, backend, settings)
    result = tools.call(
        "duplicate_video",
        {"video_id": video_id, "source_file": str(tmp_path / "x.mp4"), "target_account": "second"},
    )
    assert "not found" in result["error"]


def test_extra_tools_are_registered(store, backend, settings) -> None:
    extra = Tool("mimic_video", "test", {"type": "object", "properties": {}}, lambda args: {"ok": True})
    tools = _build(store, backend, settings, extra_tools=[extra])
    assert "mimic_video" in tools.names()
    assert tools.call("mimic_video", {}) == {"ok": True}


def test_list_calendar_tool_parses_tags(store, backend, settings) -> None:
    import datetime as dt

    slot_id = store.add_slot(dt.datetime(2026, 3, 1, tzinfo=dt.timezone.utc), "topik")
    store.update_slot(slot_id, status="drafted", title="T", tags=["a", "b"])
    tools = _build(store, backend, settings)
    result = tools.call("list_calendar", {})
    assert result["slots"][0]["tags"] == ["a", "b"]

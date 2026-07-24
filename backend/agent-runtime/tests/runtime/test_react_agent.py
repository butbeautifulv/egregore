from __future__ import annotations

import json
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from cys_core.domain.agents.models import AgentDefinition
from cys_core.runtime.react_agent import MinimalReactAgentRunner


class _FakeRegistry:
    def __init__(self, defn: AgentDefinition) -> None:
        self._defn = defn

    def get(self, name: str) -> AgentDefinition:
        return self._defn


class _FakeModel:
    def __init__(self, responses: list[AIMessage]) -> None:
        self._responses = list(responses)
        self.bound_tools: list[Any] | None = None
        self.calls: list[list[Any]] = []

    def bind_tools(self, tools: list[Any]) -> _FakeModel:
        self.bound_tools = tools
        return self

    async def ainvoke(self, messages: list[Any]) -> AIMessage:
        self.calls.append(list(messages))
        return self._responses.pop(0)


class _FakeModelConnector:
    def __init__(self, model: _FakeModel) -> None:
        self._model = model

    def create_model(self) -> _FakeModel:
        return self._model


class _FakeTool:
    def __init__(self, name: str, result: Any) -> None:
        self.name = name
        self._result = result
        self.invocations: list[dict[str, Any]] = []

    async def ainvoke(self, args: dict[str, Any]) -> Any:
        self.invocations.append(args)
        return self._result


def _defn(*, hitl_tools: dict[str, bool] | None = None) -> AgentDefinition:
    return AgentDefinition(
        name="soc",
        description="test persona",
        role="worker",
        system_prompt="You are a SOC analyst.",
        schema_name=None,
        hitl_tools=hitl_tools or {},
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arun_returns_final_answer_with_no_tool_calls():
    model = _FakeModel([AIMessage(content="hello, no tools needed")])
    runner = MinimalReactAgentRunner(registry=_FakeRegistry(_defn()), model_connector=_FakeModelConnector(model))

    result = await runner.arun("soc", "hi", session_id="s1", sandbox_tools=[])

    assert result == {"raw_response": "hello, no tools needed"}
    assert len(model.calls) == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arun_executes_a_tool_call_and_feeds_result_back():
    tool = _FakeTool("list_incidents", {"incidents": []})
    tool_call_response = AIMessage(
        content="",
        tool_calls=[{"name": "list_incidents", "args": {}, "id": "call_1"}],
    )
    final_response = AIMessage(content='{"summary": "no open incidents"}')
    model = _FakeModel([tool_call_response, final_response])
    runner = MinimalReactAgentRunner(registry=_FakeRegistry(_defn()), model_connector=_FakeModelConnector(model))

    result = await runner.arun("soc", "any open incidents?", session_id="s2", sandbox_tools=[tool])

    assert tool.invocations == [{}]
    # No schema_name on this persona -> falls to the same no-schema wrap
    # AgentRuntime._coerce_result uses: {"response": json.dumps(data)}.
    assert result == {"response": json.dumps({"summary": "no open incidents"}, ensure_ascii=False)}
    assert len(model.calls) == 2
    assert model.bound_tools == [tool]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arun_prefers_sandbox_tools_and_does_not_call_tool_registry(monkeypatch):
    """Injected sandbox_tools (job-path MCP wrappers) must be used as-is — never
    fall through to local tool_registry.resolve (MSP §58.1 / §84)."""
    tool = _FakeTool("gateway_shaped", "from-wrapper")
    tool_call_response = AIMessage(
        content="",
        tool_calls=[{"name": "gateway_shaped", "args": {"x": 1}, "id": "call_1"}],
    )
    final_response = AIMessage(content="done")
    model = _FakeModel([tool_call_response, final_response])
    runner = MinimalReactAgentRunner(registry=_FakeRegistry(_defn()), model_connector=_FakeModelConnector(model))

    def _boom(*_a, **_k):
        raise AssertionError("tool_registry.resolve must not be called when sandbox_tools is provided")

    monkeypatch.setattr("cys_core.runtime.react_agent.tool_registry.resolve", _boom)

    result = await runner.arun("soc", "use injected tool", session_id="s-inject", sandbox_tools=[tool])

    assert tool.invocations == [{"x": 1}]
    assert result == {"raw_response": "done"}
    assert model.bound_tools == [tool]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arun_gateway_on_without_sandbox_fails_closed(monkeypatch):
    model = _FakeModel([AIMessage(content="should not run")])
    runner = MinimalReactAgentRunner(registry=_FakeRegistry(_defn()), model_connector=_FakeModelConnector(model))

    monkeypatch.setattr("cys_core.runtime.react_agent.mcp_tool_registry.use_gateway", True)

    def _boom(*_a, **_k):
        raise AssertionError("tool_registry.resolve must not run when gateway is on without sandbox")

    monkeypatch.setattr("cys_core.runtime.react_agent.tool_registry.resolve", _boom)

    result = await runner.arun("soc", "hi", session_id="s-gw-no-sbx", sandbox_tools=None)

    assert "USE_TOOL_GATEWAY" in result["error"]
    assert model.calls == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arun_gateway_on_with_sandbox_id_uses_mcp_resolve(monkeypatch):
    fake_tool = _FakeTool("mcp_tool", "ok")
    resolved: list[Any] = []

    monkeypatch.setattr("cys_core.runtime.react_agent.mcp_tool_registry.use_gateway", True)

    def _fake_resolve(tool_names, sandbox_id, **kwargs):
        resolved.append({"tool_names": tool_names, "sandbox_id": sandbox_id, **kwargs})
        return [fake_tool]

    monkeypatch.setattr("cys_core.runtime.react_agent.mcp_tool_registry.resolve", _fake_resolve)
    monkeypatch.setattr(
        "cys_core.runtime.react_agent.resolve_agent_tool_names",
        lambda defn, profile_id: ["mcp_tool"],
    )

    tool_call_response = AIMessage(
        content="",
        tool_calls=[{"name": "mcp_tool", "args": {}, "id": "call_1"}],
    )
    final_response = AIMessage(content="done")
    model = _FakeModel([tool_call_response, final_response])
    runner = MinimalReactAgentRunner(registry=_FakeRegistry(_defn()), model_connector=_FakeModelConnector(model))

    result = await runner.arun(
        "soc",
        "use mcp",
        session_id="s-gw-sbx",
        sandbox_tools=None,
        sandbox_id="sbx-1",
        job_id="job-1",
        correlation_id="corr-1",
    )

    assert resolved and resolved[0]["sandbox_id"] == "sbx-1"
    assert resolved[0]["token"] == ""
    assert fake_tool.invocations == [{}]
    assert result == {"raw_response": "done"}


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arun_gateway_hitl_marker_pauses_with_checkpoint(monkeypatch):
    from cys_core.registry.mcp_tools import HITL_MARKER_KEY
    from cys_core.runtime.react_hitl_checkpoint import InMemoryReactHitlCheckpoint

    marker = json.dumps(
        {
            HITL_MARKER_KEY: True,
            "tool_name": "python_sandbox",
            "risk_level": "high",
            "approval_token": "tok-gw",
        },
        ensure_ascii=False,
    )
    tool = _FakeTool("python_sandbox", marker)
    tool_call_response = AIMessage(
        content="",
        tool_calls=[{"name": "python_sandbox", "args": {"code": "1"}, "id": "call_1"}],
    )
    model = _FakeModel([tool_call_response])
    ckpt = InMemoryReactHitlCheckpoint()
    pauses: list[dict[str, Any]] = []

    monkeypatch.setattr(
        "cys_core.runtime.react_agent.register_hitl_pause",
        lambda preview: pauses.append(preview) or preview,
    )
    runner = MinimalReactAgentRunner(
        registry=_FakeRegistry(_defn()),
        model_connector=_FakeModelConnector(model),
        hitl_checkpoint=ckpt,
    )

    result = await runner.arun("soc", "run code", session_id="s-marker", sandbox_tools=[tool])

    assert "Awaiting human approval" in result["raw_response"]
    assert pauses and pauses[0]["tool"] == "python_sandbox"
    blob = ckpt.load("s-marker")
    assert blob is not None
    assert blob["pause_kind"] == "gateway"
    assert blob["approval_token"] == "tok-gw"
    assert tool.invocations == [{"code": "1"}]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arun_persona_hitl_gate_pauses_without_executing_tool(monkeypatch):
    from cys_core.runtime.react_hitl_checkpoint import InMemoryReactHitlCheckpoint

    tool = _FakeTool("dangerous_action", "should never run")
    tool_call_response = AIMessage(
        content="",
        tool_calls=[{"name": "dangerous_action", "args": {}, "id": "call_1"}],
    )
    model = _FakeModel([tool_call_response])
    defn = _defn(hitl_tools={"dangerous_action": True})
    ckpt = InMemoryReactHitlCheckpoint()
    pauses: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "cys_core.runtime.react_agent.register_hitl_pause",
        lambda preview: pauses.append(preview) or preview,
    )
    runner = MinimalReactAgentRunner(
        registry=_FakeRegistry(defn),
        model_connector=_FakeModelConnector(model),
        hitl_checkpoint=ckpt,
    )

    result = await runner.arun("soc", "do the dangerous thing", session_id="s3", sandbox_tools=[tool])

    assert "Awaiting human approval" in result["raw_response"]
    assert tool.invocations == []
    assert ckpt.load("s3")["pause_kind"] == "persona"
    assert pauses


@pytest.mark.unit
@pytest.mark.asyncio
async def test_aresume_approve_runs_tool_and_continues(monkeypatch):
    from langchain_core.messages import HumanMessage, SystemMessage

    from cys_core.runtime.react_hitl_checkpoint import InMemoryReactHitlCheckpoint, serialize_messages

    tool = _FakeTool("dangerous_action", "ok")
    final = AIMessage(content="done after approve")
    model = _FakeModel([final])
    defn = _defn(hitl_tools={"dangerous_action": True})
    ckpt = InMemoryReactHitlCheckpoint()
    messages = [SystemMessage(content="sys"), HumanMessage(content="go")]
    # AI message with tool call already appended as in pause path
    messages.append(
        AIMessage(
            content="",
            tool_calls=[{"name": "dangerous_action", "args": {"x": 1}, "id": "call_1"}],
        )
    )
    ckpt.save(
        "s-resume",
        {
            "pause_kind": "persona",
            "persona": "soc",
            "profile_id": "cybersec-soc",
            "messages": serialize_messages(messages),
            "pending_call": {"name": "dangerous_action", "args": {"x": 1}, "id": "call_1"},
            "approval_token": "",
            "remaining_iterations": 3,
            "recursion_limit": 4,
            "sandbox_id": "",
            "job_id": "j1",
            "correlation_id": "",
            "tool_name": "dangerous_action",
            "tool_args": {"x": 1},
            "risk_level": "high",
        },
    )
    monkeypatch.setattr("cys_core.runtime.react_agent.register_hitl_pause", lambda preview: preview)
    runner = MinimalReactAgentRunner(
        registry=_FakeRegistry(defn),
        model_connector=_FakeModelConnector(model),
        hitl_checkpoint=ckpt,
    )

    result = await runner.aresume(
        "soc",
        "s-resume",
        {"decision": "approve"},
        sandbox_tools=[tool],
    )

    assert result == {"raw_response": "done after approve"}
    assert tool.invocations == [{"x": 1}]
    assert ckpt.load("s-resume") is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_aresume_reject_clears_checkpoint_without_tool():
    from cys_core.runtime.react_hitl_checkpoint import InMemoryReactHitlCheckpoint

    tool = _FakeTool("dangerous_action", "nope")
    ckpt = InMemoryReactHitlCheckpoint()
    ckpt.save(
        "s-rej",
        {
            "pause_kind": "persona",
            "messages": [],
            "pending_call": {"name": "dangerous_action", "args": {}, "id": "c1"},
            "approval_token": "",
            "remaining_iterations": 1,
            "recursion_limit": 2,
            "tool_name": "dangerous_action",
            "tool_args": {},
        },
    )
    runner = MinimalReactAgentRunner(
        registry=_FakeRegistry(_defn(hitl_tools={"dangerous_action": True})),
        model_connector=_FakeModelConnector(_FakeModel([])),
        hitl_checkpoint=ckpt,
    )

    result = await runner.aresume("soc", "s-rej", {"decision": "reject"}, sandbox_tools=[tool])

    assert "rejected" in result["error"]
    assert tool.invocations == []
    assert ckpt.load("s-rej") is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_aresume_missing_checkpoint_errors():
    from cys_core.runtime.react_hitl_checkpoint import InMemoryReactHitlCheckpoint

    runner = MinimalReactAgentRunner(
        registry=_FakeRegistry(_defn()),
        model_connector=_FakeModelConnector(_FakeModel([])),
        hitl_checkpoint=InMemoryReactHitlCheckpoint(),
    )
    result = await runner.aresume("soc", "missing", {"decision": "approve"})
    assert "checkpoint missing" in result["error"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arun_unknown_tool_name_becomes_tool_error_content_not_a_crash():
    tool_call_response = AIMessage(
        content="",
        tool_calls=[{"name": "does_not_exist", "args": {}, "id": "call_1"}],
    )
    final_response = AIMessage(content="")
    model = _FakeModel([tool_call_response, final_response])
    runner = MinimalReactAgentRunner(registry=_FakeRegistry(_defn()), model_connector=_FakeModelConnector(model))

    result = await runner.arun("soc", "call a bogus tool", session_id="s4", sandbox_tools=[])

    assert result == {"raw_response": ""}
    tool_message = model.calls[1][-1]
    assert "unknown tool" in tool_message.content


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arun_hits_recursion_limit_if_model_never_stops_calling_tools():
    tool = _FakeTool("loop_tool", "ok")
    responses = [
        AIMessage(content="", tool_calls=[{"name": "loop_tool", "args": {}, "id": f"call_{i}"}]) for i in range(3)
    ]
    model = _FakeModel(responses)
    runner = MinimalReactAgentRunner(registry=_FakeRegistry(_defn()), model_connector=_FakeModelConnector(model))

    result = await runner.arun("soc", "loop forever", session_id="s5", sandbox_tools=[tool], recursion_limit=3)

    assert result == {"error": "recursion_limit_exceeded"}
    assert len(model.calls) == 3


@pytest.mark.unit
@pytest.mark.asyncio
async def test_arun_is_registered_and_selectable_via_get_agent_runner():
    from cys_core.runtime.agent import get_agent_runner

    runner = get_agent_runner("react")

    assert isinstance(runner, MinimalReactAgentRunner)

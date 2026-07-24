from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from cys_core.application.ports.stream_context import StreamContext
from cys_core.application.reasoning.sgr_tooling import resolve_agent_tool_names
from cys_core.domain.catalog.profile_id import DEFAULT_PROFILE_ID
from cys_core.domain.messaging import extract_message_content
from cys_core.domain.parsing.json_text import parse_json_text
from cys_core.domain.policy.pure import classify_tool_risk_pure
from cys_core.domain.security.exceptions import SecurityViolation
from cys_core.domain.security.factory import get_input_sanitizer, get_output_guardrails
from cys_core.domain.security.prompt_context import REFUSAL_MESSAGE
from cys_core.domain.workers.job_budget import JobBudgetExceeded, JobBudgetTracker
from cys_core.llm import get_model_connector
from cys_core.middleware.hitl_pause import (
    build_hitl_preview,
    register_hitl_pause,
    resume_decision_approved,
)
from cys_core.registry.agents import get_agent_registry
from cys_core.registry.mcp_tools import mcp_tool_registry, parse_hitl_marker, use_approval_token
from cys_core.registry.schemas import schema_registry
from cys_core.registry.tools import tool_registry
from cys_core.runtime.react_hitl_checkpoint import (
    ReactHitlCheckpoint,
    default_react_hitl_checkpoint,
    deserialize_messages,
    serialize_messages,
)

_DEFAULT_MAX_ITERATIONS = 8


class MinimalReactAgentRunner:
    """Second `AgentRunner` implementation (`cys_core.application.ports.agent_runner.AgentRunner`)
    — proves `AGENT_RUNNER_IMPL`/`configure_agent_runner`'s registry actually lets the agent
    *core* be swapped, not just described (docs/MICROSERVICES_SPLIT_PLAN.md §1 item 2,
    MSP_BACKLOG.md §52.3 / §84 / §87). Deliberately minimal per that decision: no LangGraph, no
    middleware stack — hand-written call-model -> maybe-call-tools -> repeat loop.

    HITL pause/resume (MSP §87): persona `hitl_tools` and gateway `hitl_required` call
    `register_hitl_pause` and persist messages in a Redis (or injected) checkpoint keyed by
    `session_id`, then `aresume` continues after approve (with gateway `approval_token` when
    present). Reject clears the checkpoint without tool exec.
    """

    def __init__(
        self,
        *,
        registry=None,
        model_connector=None,
        max_iterations: int = _DEFAULT_MAX_ITERATIONS,
        hitl_checkpoint: ReactHitlCheckpoint | None = None,
    ) -> None:
        self._registry = registry or get_agent_registry()
        self._model_connector = model_connector or get_model_connector()
        self._sanitizer = get_input_sanitizer()
        self._guardrails = get_output_guardrails()
        self._max_iterations = max_iterations
        self._hitl_checkpoint = hitl_checkpoint

    def _checkpoint(self) -> ReactHitlCheckpoint:
        if self._hitl_checkpoint is None:
            self._hitl_checkpoint = default_react_hitl_checkpoint()
        return self._hitl_checkpoint

    def _resolve_tools(
        self,
        defn,
        profile_id: str,
        sandbox_tools: list[Any] | None,
        *,
        name: str,
        sandbox_id: str | None,
        job_id: str | None,
        correlation_id: str | None,
    ) -> list[Any]:
        if sandbox_tools is not None:
            return sandbox_tools
        if mcp_tool_registry.use_gateway:
            if not sandbox_id:
                raise ValueError(
                    "USE_TOOL_GATEWAY=true requires sandbox_id or sandbox_tools; "
                    "refusing local tool_registry bypass (docs/MSP_BACKLOG.md §84)"
                )
            tool_names = resolve_agent_tool_names(defn, profile_id)
            return mcp_tool_registry.resolve(
                tool_names,
                sandbox_id,
                persona=name,
                job_id=job_id or "",
                correlation_id=correlation_id or "",
                profile_id=profile_id,
                token="",
            )
        tool_names = resolve_agent_tool_names(defn, profile_id)
        return tool_registry.resolve(tool_names, profile_id=profile_id)

    def _finalize(self, response: AIMessage, defn) -> dict[str, Any]:
        text = extract_message_content(response.content)
        data = parse_json_text(text)
        if data is None:
            return {"raw_response": text}
        schema = schema_registry.get(defn.schema_name)
        if schema:
            try:
                validated = self._guardrails.validate_schema(data, schema)
                return validated.model_dump()
            except SecurityViolation:
                return data
        return self._guardrails.validate_output({"response": json.dumps(data, ensure_ascii=False)})

    def _pause_for_hitl(
        self,
        *,
        session_id: str,
        persona: str,
        tool_name: str,
        tool_args: dict[str, Any],
        risk_level: str,
        pause_kind: str,
        messages: list[Any],
        pending_call: dict[str, Any],
        approval_token: str = "",
        remaining_iterations: int,
        profile_id: str,
        recursion_limit: int,
        sandbox_id: str | None,
        job_id: str | None,
        correlation_id: str | None,
    ) -> dict[str, Any]:
        payload = {
            "pause_kind": pause_kind,
            "persona": persona,
            "profile_id": profile_id,
            "messages": serialize_messages(messages),
            "pending_call": pending_call,
            "approval_token": approval_token,
            "remaining_iterations": remaining_iterations,
            "recursion_limit": recursion_limit,
            "sandbox_id": sandbox_id or "",
            "job_id": job_id or "",
            "correlation_id": correlation_id or "",
            "tool_name": tool_name,
            "tool_args": tool_args,
            "risk_level": risk_level,
        }
        ckpt = self._checkpoint()
        try:
            ckpt.save(session_id, payload)
        except Exception as exc:  # noqa: BLE001 - fail closed; do not register orphan AWAITING
            return {"error": f"react HITL checkpoint save failed: {exc}"}
        preview = build_hitl_preview(
            tool_name=tool_name,
            tool_args=tool_args,
            risk_level=risk_level,
            session_id=session_id,
            persona=persona,
        )
        try:
            register_hitl_pause(preview)
        except Exception as exc:  # noqa: BLE001
            ckpt.clear(session_id)
            return {"error": f"react HITL pause register failed: {exc}"}
        return {
            "raw_response": (
                f"Awaiting human approval for tool '{tool_name}' "
                f"(approval_id={preview.get('approval_id', '')})."
            )
        }

    def _tool_content(self, result: Any) -> str:
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False, default=str)

    async def _continue_loop(
        self,
        *,
        name: str,
        defn,
        messages: list[Any],
        tools_by_name: dict[str, Any],
        hitl_gated: set[str],
        sid: str,
        profile_id: str,
        remaining: int,
        recursion_limit: int,
        sandbox_id: str | None,
        job_id: str | None,
        correlation_id: str | None,
        bound_model: Any,
    ) -> dict[str, Any]:
        try:
            for _ in range(max(0, remaining)):
                response = await bound_model.ainvoke(messages)
                messages.append(response)
                JobBudgetTracker.record_tokens(sid, JobBudgetTracker.estimate_tokens(str(response.content)))
                tool_calls = getattr(response, "tool_calls", None) or []
                if not tool_calls:
                    self._checkpoint().clear(sid)
                    return self._finalize(response, defn)
                for call in tool_calls:
                    outcome = await self._handle_tool_call(
                        call=call,
                        messages=messages,
                        tools_by_name=tools_by_name,
                        hitl_gated=hitl_gated,
                        name=name,
                        sid=sid,
                        profile_id=profile_id,
                        remaining_iterations=remaining - 1,
                        recursion_limit=recursion_limit,
                        sandbox_id=sandbox_id,
                        job_id=job_id,
                        correlation_id=correlation_id,
                    )
                    if outcome is not None:
                        return outcome
        except JobBudgetExceeded as exc:
            self._checkpoint().clear(sid)
            return {"error": str(exc)}
        self._checkpoint().clear(sid)
        return {"error": "recursion_limit_exceeded"}

    async def _handle_tool_call(
        self,
        *,
        call: dict[str, Any],
        messages: list[Any],
        tools_by_name: dict[str, Any],
        hitl_gated: set[str],
        name: str,
        sid: str,
        profile_id: str,
        remaining_iterations: int,
        recursion_limit: int,
        sandbox_id: str | None,
        job_id: str | None,
        correlation_id: str | None,
    ) -> dict[str, Any] | None:
        """Execute one tool call or pause. Returns a result dict if run should stop."""
        tool_name = call["name"]
        tool_args = call.get("args") or {}
        if not isinstance(tool_args, dict):
            tool_args = {}
        pending_call = {
            "name": tool_name,
            "args": tool_args,
            "id": call.get("id", ""),
        }
        if tool_name in hitl_gated:
            risk = classify_tool_risk_pure(tool_name)
            return self._pause_for_hitl(
                session_id=sid,
                persona=name,
                tool_name=tool_name,
                tool_args=tool_args,
                risk_level=getattr(risk, "value", str(risk)),
                pause_kind="persona",
                messages=messages,
                pending_call=pending_call,
                remaining_iterations=remaining_iterations,
                profile_id=profile_id,
                recursion_limit=recursion_limit,
                sandbox_id=sandbox_id,
                job_id=job_id,
                correlation_id=correlation_id,
            )
        tool = tools_by_name.get(tool_name)
        if tool is None:
            content = f"error: unknown tool '{tool_name}'"
        else:
            try:
                result = await tool.ainvoke(tool_args)
            except Exception as exc:  # noqa: BLE001
                result = f"error: {exc}"
            content = self._tool_content(result)
        marker = parse_hitl_marker(content)
        if marker:
            return self._pause_for_hitl(
                session_id=sid,
                persona=name,
                tool_name=tool_name,
                tool_args=tool_args,
                risk_level=str(marker.get("risk_level") or ""),
                pause_kind="gateway",
                messages=messages,
                pending_call=pending_call,
                approval_token=str(marker.get("approval_token") or ""),
                remaining_iterations=remaining_iterations,
                profile_id=profile_id,
                recursion_limit=recursion_limit,
                sandbox_id=sandbox_id,
                job_id=job_id,
                correlation_id=correlation_id,
            )
        messages.append(ToolMessage(content=content, tool_call_id=call.get("id", "")))
        JobBudgetTracker.record_tokens(sid, JobBudgetTracker.estimate_tokens(content))
        return None

    async def arun(
        self,
        name: str,
        user_input: str,
        *,
        session_id: str | None = None,
        sandbox_tools: list[Any] | None = None,
        job_id: str | None = None,
        event_id: str | None = None,
        correlation_id: str | None = None,
        tenant_id: str | None = None,
        investigation_id: str | None = None,
        sandbox_id: str | None = None,
        stream_context: StreamContext | None = None,
        recursion_limit: int | None = None,
        profile_id: str | None = None,
    ) -> dict[str, Any]:
        _ = (event_id, tenant_id, investigation_id, stream_context)
        defn = self._registry.get(name)
        sid = session_id or f"agent-{name}"
        try:
            sanitized = self._sanitizer.sanitize(user_input, source="user")
        except SecurityViolation:
            return {"error": REFUSAL_MESSAGE}

        resolved_profile_id = profile_id or DEFAULT_PROFILE_ID
        try:
            tools = self._resolve_tools(
                defn,
                resolved_profile_id,
                sandbox_tools,
                name=name,
                sandbox_id=sandbox_id,
                job_id=job_id,
                correlation_id=correlation_id,
            )
        except ValueError as exc:
            return {"error": str(exc)}
        tools_by_name = {tool.name: tool for tool in tools}
        hitl_gated = {tool_name for tool_name, gated in (defn.hitl_tools or {}).items() if gated}

        model = self._model_connector.create_model()
        bound_model = model.bind_tools(tools) if tools else model
        limit = recursion_limit or self._max_iterations
        messages: list[Any] = [SystemMessage(content=defn.system_prompt), HumanMessage(content=sanitized)]

        try:
            JobBudgetTracker.record_tokens(sid, JobBudgetTracker.estimate_tokens(sanitized))
            for i in range(limit):
                response = await bound_model.ainvoke(messages)
                messages.append(response)
                JobBudgetTracker.record_tokens(sid, JobBudgetTracker.estimate_tokens(str(response.content)))
                tool_calls = getattr(response, "tool_calls", None) or []
                if not tool_calls:
                    return self._finalize(response, defn)
                for call in tool_calls:
                    outcome = await self._handle_tool_call(
                        call=call,
                        messages=messages,
                        tools_by_name=tools_by_name,
                        hitl_gated=hitl_gated,
                        name=name,
                        sid=sid,
                        profile_id=resolved_profile_id,
                        remaining_iterations=limit - i - 1,
                        recursion_limit=limit,
                        sandbox_id=sandbox_id,
                        job_id=job_id,
                        correlation_id=correlation_id,
                    )
                    if outcome is not None:
                        return outcome
        except JobBudgetExceeded as exc:
            return {"error": str(exc)}

        return {"error": "recursion_limit_exceeded"}

    async def aresume(
        self,
        name: str,
        session_id: str,
        resume: dict[str, Any],
        *,
        sandbox_tools: list | None = None,
        tenant_id: str | None = None,
        investigation_id: str | None = None,
        profile_id: str | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        _ = (tenant_id, investigation_id)
        ckpt = self._checkpoint()
        blob = ckpt.load(session_id)
        if blob is None:
            return {"error": "react HITL checkpoint missing for session — cannot resume"}

        if not resume_decision_approved(resume):
            ckpt.clear(session_id)
            return {"error": "tool execution rejected by human reviewer"}

        defn = self._registry.get(name)
        resolved_profile_id = profile_id or blob.get("profile_id") or DEFAULT_PROFILE_ID
        sandbox_id = blob.get("sandbox_id") or None
        correlation_id = blob.get("correlation_id") or ""
        try:
            tools = self._resolve_tools(
                defn,
                resolved_profile_id,
                sandbox_tools,
                name=name,
                sandbox_id=sandbox_id,
                job_id=job_id or blob.get("job_id") or "",
                correlation_id=correlation_id,
            )
        except ValueError as exc:
            ckpt.clear(session_id)
            return {"error": str(exc)}
        tools_by_name = {tool.name: tool for tool in tools}
        hitl_gated = {tool_name for tool_name, gated in (defn.hitl_tools or {}).items() if gated}

        messages = deserialize_messages(list(blob.get("messages") or []))
        pending = dict(blob.get("pending_call") or {})
        tool_name = str(pending.get("name") or blob.get("tool_name") or "")
        raw_args = pending.get("args")
        tool_args: dict[str, Any] = dict(raw_args) if isinstance(raw_args, dict) else {}
        override_args = resume.get("tool_args")
        if isinstance(override_args, dict) and override_args:
            tool_args = dict(override_args)
        tool_call_id = str(pending.get("id") or "")

        tool = tools_by_name.get(tool_name)
        if tool is None:
            ckpt.clear(session_id)
            return {"error": f"unknown tool '{tool_name}' on react HITL resume"}

        token = str(blob.get("approval_token") or "")
        pause_kind = str(blob.get("pause_kind") or "")
        try:
            if pause_kind == "gateway" and token:
                with use_approval_token(token):
                    result = await tool.ainvoke(tool_args)
            else:
                result = await tool.ainvoke(tool_args)
        except Exception as exc:  # noqa: BLE001
            ckpt.clear(session_id)
            return {"error": f"tool '{tool_name}' failed on resume: {exc}"}

        content = self._tool_content(result)
        marker = parse_hitl_marker(content)
        if marker:
            # Dual-check: re-pause with gateway token (parity §83), keep prior messages.
            return self._pause_for_hitl(
                session_id=session_id,
                persona=name,
                tool_name=tool_name,
                tool_args=tool_args,
                risk_level=str(marker.get("risk_level") or ""),
                pause_kind="gateway",
                messages=messages,
                pending_call={"name": tool_name, "args": tool_args, "id": tool_call_id},
                approval_token=str(marker.get("approval_token") or ""),
                remaining_iterations=int(blob.get("remaining_iterations") or self._max_iterations),
                profile_id=resolved_profile_id,
                recursion_limit=int(blob.get("recursion_limit") or self._max_iterations),
                sandbox_id=sandbox_id,
                job_id=job_id or blob.get("job_id") or "",
                correlation_id=correlation_id,
            )

        messages.append(ToolMessage(content=content, tool_call_id=tool_call_id))
        JobBudgetTracker.record_tokens(session_id, JobBudgetTracker.estimate_tokens(content))

        model = self._model_connector.create_model()
        bound_model = model.bind_tools(tools) if tools else model
        remaining = int(blob.get("remaining_iterations") or self._max_iterations)
        limit = int(blob.get("recursion_limit") or self._max_iterations)
        return await self._continue_loop(
            name=name,
            defn=defn,
            messages=messages,
            tools_by_name=tools_by_name,
            hitl_gated=hitl_gated,
            sid=session_id,
            profile_id=resolved_profile_id,
            remaining=remaining,
            recursion_limit=limit,
            sandbox_id=sandbox_id,
            job_id=job_id or blob.get("job_id") or "",
            correlation_id=correlation_id,
            bound_model=bound_model,
        )

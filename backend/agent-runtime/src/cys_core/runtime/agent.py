from __future__ import annotations

import json
from collections.abc import Callable
from functools import lru_cache
from typing import Any, TypeVar, cast

from langchain.agents import create_agent
from langchain.agents.middleware.human_in_the_loop import HumanInTheLoopMiddleware, InterruptOnConfig
from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.types import Command
from pydantic import BaseModel

from cys_core.application.policy_resolver import get_profile_policy_resolver
from cys_core.application.ports import AgentRunner, ModelConnector, PersistenceContext
from cys_core.application.ports.stream_context import StreamContext
from cys_core.application.reasoning.sgr_tooling import (
    resolve_agent_tool_names,
    resolve_sgr_for_agent,
    scope_allowed_tools,
)
from cys_core.application.runtime_config import (
    get_budget_use_api_usage,
    get_consultant_graph_recursion_limit,
    get_consultant_two_phase_graph,
    get_context_summary_enabled,
    get_egregore_json_tool_call_fallback,
    get_egregore_one_tool_per_turn,
    get_keep_tool_results,
    get_sgr_iron_max_retries,
    get_stage,
    get_stream_agent_token_streaming,
)
from cys_core.application.workers.finding_quality import normalize_finding_payload, preserve_planned_tool_calls
from cys_core.domain.agents.policies import build_interrupt_on
from cys_core.domain.catalog.profile_id import DEFAULT_PROFILE_ID
from cys_core.domain.memory.services import MemoryReadService
from cys_core.domain.messaging import extract_message_content
from cys_core.domain.parsing.json_text import parse_json_text as _parse_json_text
from cys_core.domain.security.exceptions import SecurityViolation
from cys_core.domain.security.factory import get_input_sanitizer, get_output_guardrails
from cys_core.domain.security.prompt_context import REFUSAL_MESSAGE
from cys_core.domain.workers.job_budget import JobBudgetExceeded, JobBudgetTracker
from cys_core.infrastructure.observability.budget_usage_callback import build_budget_usage_callback
from cys_core.infrastructure.observability.egress_streaming_callback import (
    build_egress_streaming_callbacks,
)
from cys_core.llm import get_model_connector, get_persona_recursion_limit
from cys_core.middleware.context_summary_middleware import ContextSummaryMiddleware
from cys_core.middleware.follow_up_tool_middleware import FollowUpToolMiddleware
from cys_core.middleware.memory_context_middleware import MemoryContextMiddleware
from cys_core.middleware.one_tool_middleware import OneToolPerTurnMiddleware
from cys_core.middleware.prompt_context_middleware import PromptContextMiddleware
from cys_core.middleware.scope_middleware import ScopeMiddleware
from cys_core.middleware.security_middleware import SecurityMiddleware
from cys_core.middleware.tool_coercion_middleware import ToolCoercionMiddleware
from cys_core.middleware.tool_dedup_middleware import ToolDedupMiddleware
from cys_core.middleware.tool_ladder_middleware import ToolLadderMiddleware
from cys_core.observability.metrics import metrics
from cys_core.observability.trace_attributes import build_sgr_trace_metadata, merge_langchain_config
from cys_core.registry.agents import AgentDefinition, AgentRegistry, get_agent_registry
from cys_core.registry.schemas import schema_registry
from cys_core.registry.tools import tool_registry
from cys_core.runtime.consultant_graph import build_consultant_graph
from cys_core.runtime.react_agent import MinimalReactAgentRunner

T = TypeVar("T", bound=BaseModel)


def _structured_has_content(data: dict[str, Any]) -> bool:
    for value in data.values():
        if isinstance(value, str) and value.strip():
            return True
        if isinstance(value, list) and value:
            return True
        if isinstance(value, (int, float)) and value not in (0, 0.0):
            return True
    return False


def _default_sync_persistence() -> PersistenceContext:
    from cys_core.application.ports.persistence_provider import get_sync_persistence

    return get_sync_persistence()


async def _default_async_persistence() -> PersistenceContext:
    from cys_core.application.ports.persistence_provider import get_async_persistence

    return await get_async_persistence()


_memory_reader: MemoryReadService | None = None


def configure_runtime_memory_reader(reader: MemoryReadService | None) -> None:
    global _memory_reader
    _memory_reader = reader


def _default_memory_reader() -> MemoryReadService | None:
    return _memory_reader


class AgentRuntime:
    """Single entry point for creating and running config-driven agents."""

    def __init__(
        self,
        registry: AgentRegistry | None = None,
        model_connector: ModelConnector | None = None,
        *,
        persistence_context: PersistenceContext | None = None,
        async_persistence_provider: Callable[[], Any] | None = None,
        sync_persistence_provider: Callable[[], PersistenceContext] | None = None,
        memory_reader: MemoryReadService | None = None,
    ) -> None:
        self.registry = registry or get_agent_registry()
        self.model_connector = model_connector or get_model_connector()
        self.sanitizer = get_input_sanitizer()
        self.guardrails = get_output_guardrails()
        self._persistence_context = persistence_context
        self._sync_persistence_provider = sync_persistence_provider or _default_sync_persistence
        self._async_persistence_provider = async_persistence_provider or _default_async_persistence
        self._memory_reader = memory_reader if memory_reader is not None else _default_memory_reader()

    def _sync_persistence(self) -> PersistenceContext:
        if self._persistence_context is not None:
            return self._persistence_context
        return self._sync_persistence_provider()

    async def _async_persistence(self) -> PersistenceContext:
        if self._persistence_context is not None:
            return self._persistence_context
        return await self._async_persistence_provider()

    def _build_middleware(
        self,
        defn: AgentDefinition,
        session_id: str,
        *,
        tenant_id: str = "default",
        investigation_id: str = "",
        goal: str = "",
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> list[Any]:
        middleware: list[Any] = [
            PromptContextMiddleware(
                agent_id=defn.name,
                system_prompt_digest=defn.system_prompt_digest,
                session_id=session_id,
                sanitizer=self.sanitizer,
                guardrails=self.guardrails,
            ),
        ]
        if self._memory_reader is not None and investigation_id:
            middleware.append(
                MemoryContextMiddleware(
                    self._memory_reader,
                    tenant_id=tenant_id,
                    investigation_id=investigation_id,
                )
            )
        if get_context_summary_enabled():
            from cys_core.infrastructure.context.factory import get_context_summarizer

            middleware.append(
                ContextSummaryMiddleware(
                    get_context_summarizer(),
                    goal=goal,
                    keep_tool_results=get_keep_tool_results(),
                )
            )
        from cys_core.middleware.sgr_one_tool_middleware import SgrOneToolMiddleware
        from cys_core.middleware.sgr_reasoning_middleware import SchemaGuidedReasoningMiddleware
        from cys_core.middleware.sgr_session import SgrSessionState

        sgr = resolve_sgr_for_agent(defn, profile_id)
        middleware.extend(
            [
                ScopeMiddleware(allowed_tools=scope_allowed_tools(defn, profile_id)),
                ToolCoercionMiddleware(),
                ToolDedupMiddleware(persona=defn.name),
                ToolLadderMiddleware(persona=defn.name),
                FollowUpToolMiddleware(),
                SecurityMiddleware(agent_id=defn.name, session_id=session_id, profile_id=profile_id),
            ]
        )
        interrupt_on = build_interrupt_on(defn.hitl_tools)
        if interrupt_on:
            middleware.append(
                HumanInTheLoopMiddleware(interrupt_on=cast(dict[str, bool | InterruptOnConfig], interrupt_on))
            )

        if sgr.enabled:
            session = SgrSessionState()
            middleware.append(SchemaGuidedReasoningMiddleware(policy=sgr, session=session))
            middleware.append(SgrOneToolMiddleware(session=session))
        elif get_egregore_one_tool_per_turn():
            middleware.append(OneToolPerTurnMiddleware(persona=defn.name))
        if get_egregore_json_tool_call_fallback():
            from cys_core.middleware.json_tool_call_middleware import JsonToolCallMiddleware

            middleware.append(JsonToolCallMiddleware())
        return middleware

    def _build_synthesize_middleware(
        self,
        defn: AgentDefinition,
        session_id: str,
        *,
        tenant_id: str = "default",
        investigation_id: str = "",
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> list[Any]:
        """Middleware for consultant synthesize phase: no tools, no SGR, no ladder."""
        middleware: list[Any] = [
            PromptContextMiddleware(
                agent_id=defn.name,
                system_prompt_digest=defn.system_prompt_digest,
                session_id=session_id,
                sanitizer=self.sanitizer,
                guardrails=self.guardrails,
            ),
        ]
        if self._memory_reader is not None and investigation_id:
            middleware.append(
                MemoryContextMiddleware(
                    self._memory_reader,
                    tenant_id=tenant_id,
                    investigation_id=investigation_id,
                )
            )
        middleware.append(
            SecurityMiddleware(agent_id=defn.name, session_id=session_id, profile_id=profile_id)
        )
        return middleware

    def _resolve_tools(
        self,
        defn: AgentDefinition,
        *,
        session_id: str,
        profile_id: str,
        extra_tools: list | None,
    ) -> list:
        tool_names = resolve_agent_tool_names(defn, profile_id)
        tools = tool_registry.resolve(tool_names, profile_id=profile_id)
        if extra_tools:
            tools = [*tools, *extra_tools]
        if defn.skills:
            from cys_core.registry.skills_tool import make_load_skill_tool

            tools.append(make_load_skill_tool(defn.skills, persona=defn.name, job_id=session_id))
        return tools

    def _build_agent(
        self,
        defn: AgentDefinition,
        *,
        model: BaseChatModel | None,
        tools: list,
        checkpointer,
        store,
        session_id: str,
        tenant_id: str,
        investigation_id: str,
        profile_id: str,
        goal: str,
        job_id: str = "",
    ):
        if defn.name == "consultant" and get_consultant_two_phase_graph():
            return build_consultant_graph(
                self,
                defn,
                model=model,
                tools=tools,
                checkpointer=checkpointer,
                store=store,
                session_id=session_id,
                tenant_id=tenant_id,
                investigation_id=investigation_id,
                profile_id=profile_id,
                goal=goal,
                job_id=job_id or session_id,
            )
        schema = schema_registry.get(defn.schema_name)
        return create_agent(
            model=model or self.model_connector.create_model(),
            tools=tools,
            system_prompt=defn.system_prompt,
            middleware=self._build_middleware(
                defn,
                session_id,
                tenant_id=tenant_id,
                investigation_id=investigation_id,
                goal=goal or investigation_id,
                profile_id=profile_id,
            ),
            response_format=schema,
            checkpointer=checkpointer,
            store=store,
            name=defn.name,
        )

    def create(
        self,
        defn: AgentDefinition,
        *,
        model: BaseChatModel | None = None,
        session_id: str = "default",
        use_checkpointer: bool = True,
        extra_tools: list | None = None,
        tenant_id: str = "default",
        investigation_id: str = "",
        profile_id: str = DEFAULT_PROFILE_ID,
        goal: str = "",
        job_id: str = "",
    ):
        tools = self._resolve_tools(defn, session_id=session_id, profile_id=profile_id, extra_tools=extra_tools)
        persistence = self._sync_persistence()
        checkpointer = persistence.checkpointer if use_checkpointer else None
        store = persistence.store if use_checkpointer else None
        return self._build_agent(
            defn,
            model=model,
            tools=tools,
            checkpointer=checkpointer,
            store=store,
            session_id=session_id,
            tenant_id=tenant_id,
            investigation_id=investigation_id,
            profile_id=profile_id,
            goal=goal,
            job_id=job_id,
        )

    async def acreate(
        self,
        defn: AgentDefinition,
        *,
        model: BaseChatModel | None = None,
        session_id: str = "default",
        use_checkpointer: bool = True,
        extra_tools: list | None = None,
        sandbox_tools: list | None = None,
        tenant_id: str = "default",
        investigation_id: str = "",
        profile_id: str = DEFAULT_PROFILE_ID,
        goal: str = "",
        job_id: str = "",
    ):
        if sandbox_tools is not None:
            tools = sandbox_tools
        else:
            tools = self._resolve_tools(defn, session_id=session_id, profile_id=profile_id, extra_tools=extra_tools)

        persistence = await self._async_persistence()
        checkpointer = persistence.checkpointer if use_checkpointer else None
        store = persistence.store if use_checkpointer else None
        return self._build_agent(
            defn,
            model=model,
            tools=tools,
            checkpointer=checkpointer,
            store=store,
            session_id=session_id,
            tenant_id=tenant_id,
            investigation_id=investigation_id,
            profile_id=profile_id,
            goal=goal,
            job_id=job_id,
        )

    def run(
        self,
        name: str,
        user_input: str,
        *,
        session_id: str | None = None,
        tenant_id: str = "default",
        investigation_id: str = "",
    ) -> dict[str, Any]:
        defn = self.registry.get(name)
        sid = session_id or f"agent-{name}"
        agent = self.create(
            defn,
            session_id=sid,
            tenant_id=tenant_id,
            investigation_id=investigation_id,
        )
        schema = schema_registry.get(defn.schema_name)
        return self._invoke(
            agent,
            user_input,
            session_id=sid,
            schema=schema,
            agent_id=name,
            tenant_id=tenant_id,
            investigation_id=investigation_id,
        )

    async def arun(
        self,
        name: str,
        user_input: str,
        *,
        session_id: str | None = None,
        sandbox_tools: list | None = None,
        recursion_limit: int | None = None,
        job_id: str | None = None,
        event_id: str | None = None,
        correlation_id: str | None = None,
        tenant_id: str | None = None,
        investigation_id: str | None = None,
        sandbox_id: str | None = None,
        profile_id: str | None = None,
        stream_context: StreamContext | None = None,
    ) -> dict[str, Any]:
        tenant_id = tenant_id or "default"
        job_id = job_id or ""
        event_id = event_id or ""
        correlation_id = correlation_id or ""
        sandbox_id = sandbox_id or ""
        defn = self.registry.get(name)
        sid = session_id or f"agent-{name}"
        inv_id = investigation_id or correlation_id or event_id or ""
        entries_loaded = 0
        if self._memory_reader is not None and inv_id:
            entries_loaded = len(
                self._memory_reader.query_investigation(tenant_id, inv_id, limit=10, requesting_tenant_id=tenant_id)
            )
        profile_id = profile_id or DEFAULT_PROFILE_ID
        agent = await self.acreate(
            defn,
            session_id=sid,
            sandbox_tools=sandbox_tools,
            tenant_id=tenant_id,
            investigation_id=inv_id,
            profile_id=profile_id,
            goal=user_input,
            job_id=job_id,
        )
        schema = schema_registry.get(defn.schema_name)
        sgr_metadata = self._run_sgr_preflight(
            defn,
            user_input,
            profile_id=profile_id,
        )
        effective_recursion = recursion_limit
        if effective_recursion is None and defn.name == "consultant" and get_consultant_two_phase_graph():
            effective_recursion = get_consultant_graph_recursion_limit()
        result = await self._ainvoke(
            agent,
            user_input,
            session_id=sid,
            schema=schema,
            recursion_limit=effective_recursion,
            agent_id=defn.name,
            job_id=job_id,
            event_id=event_id,
            correlation_id=correlation_id,
            investigation_id=inv_id,
            tenant_id=tenant_id,
            sandbox_id=sandbox_id,
            memory_entries_loaded=entries_loaded,
            sgr_metadata=sgr_metadata,
            stream_context=stream_context,
        )
        if sgr_metadata and isinstance(result, dict) and "error" not in result:
            result = {**result, "sgr_metadata": sgr_metadata}
        return result

    @staticmethod
    def _sgr_preflight_result(mode: str, phase: str, res: Any) -> dict[str, Any]:
        return {
            "mode": mode,
            "selected_tool": res.selected_tool,
            "tool_args": res.tool_args,
            "reasoning": res.reasoning.model_dump(),
            **build_sgr_trace_metadata(
                phase=phase,
                task_completed=res.reasoning.task_completed,
                enough_data=res.reasoning.enough_data,
            ),
        }

    def _run_sgr_preflight(
        self,
        defn: AgentDefinition,
        user_input: str,
        *,
        profile_id: str,
    ) -> dict[str, Any]:
        sgr = resolve_sgr_for_agent(defn, profile_id)
        if not sgr.enabled or sgr.mode == "off":
            return {}
        tool_names = resolve_agent_tool_names(defn, profile_id)
        try:
            if sgr.mode == "sgr_hybrid":
                from cys_core.application.reasoning.sgr_runtime import SgrHybridRuntime

                hres = SgrHybridRuntime().reason_then_act(prompt=user_input, tool_names=tool_names)
                return self._sgr_preflight_result(sgr.mode, "hybrid_reason_then_act", hres)
            if sgr.mode == "sgr_iron":
                from cys_core.application.reasoning.sgr_iron import SgrIronRuntime

                profile_policy = get_profile_policy_resolver().policy(profile_id)
                ires = SgrIronRuntime(max_retries=get_sgr_iron_max_retries()).reason_then_act(
                    prompt=user_input,
                    tool_names=tool_names,
                    profile_id=profile_id,
                    policy=profile_policy,
                )
                return self._sgr_preflight_result(sgr.mode, "iron_reason_then_act", ires)
        except Exception:
            return {"mode": sgr.mode, "error": "sgr_preflight_failed"}
        return {}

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
        # sandbox_tools must match the paused run's gateway-backed tools; rebuilding
        # with catalog defaults bypasses tool-gateway HITL on LangGraph replay
        # (docs/MSP_BACKLOG.md §61.4 / §83 live reject proof).
        defn = self.registry.get(name)
        agent = await self.acreate(
            defn,
            session_id=session_id,
            sandbox_tools=sandbox_tools,
            tenant_id=tenant_id or "default",
            investigation_id=investigation_id or "",
            profile_id=profile_id or DEFAULT_PROFILE_ID,
            job_id=job_id or "",
        )
        schema = schema_registry.get(defn.schema_name)
        config = merge_langchain_config(
            {
                "configurable": {"thread_id": session_id},
                "callbacks": self.model_connector.callbacks(),
                "recursion_limit": get_persona_recursion_limit(name),
            },
            persona=name,
            session_id=session_id,
            trace_name=f"egregore-{name}-resume",
        )
        result = await agent.ainvoke(Command(resume=resume), config=config)
        return self._coerce_result(result, schema=schema)

    def _invoke(
        self,
        agent,
        user_input: str,
        *,
        session_id: str,
        schema: type[BaseModel] | None,
        agent_id: str = "",
        tenant_id: str = "default",
        investigation_id: str = "",
        correlation_id: str = "",
    ) -> dict[str, Any]:
        try:
            sanitized = self.sanitizer.sanitize(user_input, source="user")
        except SecurityViolation:
            return {"error": REFUSAL_MESSAGE}
        JobBudgetTracker.record_tokens(session_id, JobBudgetTracker.estimate_tokens(sanitized))
        config = merge_langchain_config(
            {
                "configurable": {"thread_id": session_id},
                "callbacks": self.model_connector.callbacks(),
                "recursion_limit": get_persona_recursion_limit(agent_id or "agent"),
            },
            persona=agent_id or "agent",
            session_id=session_id,
            tenant_id=tenant_id,
            investigation_id=investigation_id,
            correlation_id=correlation_id,
        )
        result = agent.invoke(
            {"messages": [{"role": "user", "content": sanitized}]},
            config=config,
        )
        return self._coerce_result(result, schema=schema)

    def _build_ainvoke_config(
        self,
        *,
        session_id: str,
        recursion_limit: int | None,
        agent_id: str,
        job_id: str,
        event_id: str,
        correlation_id: str,
        investigation_id: str,
        tenant_id: str,
        sandbox_id: str,
        memory_entries_loaded: int,
        sgr_metadata: dict[str, Any] | None,
        stream_context: StreamContext | None,
        use_api_usage: bool,
    ) -> dict[str, Any]:
        callbacks = list(self.model_connector.callbacks())
        callbacks.append(build_budget_usage_callback(session_id, use_api_usage=use_api_usage))
        if stream_context is not None:
            callbacks.extend(build_egress_streaming_callbacks(stream_context))
        return merge_langchain_config(
            {
                "configurable": {"thread_id": session_id},
                "callbacks": callbacks,
                "recursion_limit": recursion_limit or get_persona_recursion_limit(agent_id),
                "metadata": dict(sgr_metadata or {}),
            },
            persona=agent_id or session_id,
            job_id=job_id,
            event_id=event_id,
            correlation_id=correlation_id,
            investigation_id=investigation_id,
            session_id=session_id,
            tenant_id=tenant_id,
            sandbox_id=sandbox_id,
            memory_entries_loaded=memory_entries_loaded,
        )

    @staticmethod
    def _values_from_astream_chunk(chunk: Any) -> Any | None:
        """Extract the state snapshot from a LangGraph astream item."""
        if isinstance(chunk, tuple) and len(chunk) == 2:
            mode, data = chunk
            if mode == "values":
                return data
            return None
        return chunk

    @staticmethod
    async def _call_agent(
        agent, input_payload: dict[str, Any], config: dict[str, Any], *, stream_context: StreamContext | None
    ) -> Any:
        if stream_context is not None and get_stream_agent_token_streaming():
            result = None
            # "messages" drives per-token LLM streaming (egress assistant_delta callbacks);
            # "values" preserves the final graph state for _coerce_result.
            async for chunk in agent.astream(
                input_payload,
                config=config,
                stream_mode=["messages", "values"],
            ):
                values = AgentRuntime._values_from_astream_chunk(chunk)
                if values is not None:
                    result = values
            if result is None:
                result = await agent.ainvoke(input_payload, config=config)
            return result
        return await agent.ainvoke(input_payload, config=config)

    async def _ainvoke(
        self,
        agent,
        user_input: str,
        *,
        session_id: str,
        schema: type[BaseModel] | None,
        recursion_limit: int | None = None,
        agent_id: str = "",
        job_id: str = "",
        event_id: str = "",
        correlation_id: str = "",
        investigation_id: str = "",
        tenant_id: str = "default",
        sandbox_id: str = "",
        memory_entries_loaded: int = 0,
        sgr_metadata: dict[str, Any] | None = None,
        stream_context: StreamContext | None = None,
    ) -> dict[str, Any]:
        try:
            sanitized = self.sanitizer.sanitize(user_input, source="user")
        except SecurityViolation:
            metrics.record_sanitizer_block("user", "hard")
            return {"error": REFUSAL_MESSAGE}
        use_api_usage = get_budget_use_api_usage()
        if not use_api_usage:
            JobBudgetTracker.record_tokens(session_id, JobBudgetTracker.estimate_tokens(sanitized))
        config = self._build_ainvoke_config(
            session_id=session_id,
            recursion_limit=recursion_limit,
            agent_id=agent_id,
            job_id=job_id,
            event_id=event_id,
            correlation_id=correlation_id,
            investigation_id=investigation_id,
            tenant_id=tenant_id,
            sandbox_id=sandbox_id,
            memory_entries_loaded=memory_entries_loaded,
            sgr_metadata=sgr_metadata,
            stream_context=stream_context,
            use_api_usage=use_api_usage,
        )
        try:
            input_payload = {"messages": [{"role": "user", "content": sanitized}]}
            result = await self._call_agent(agent, input_payload, config, stream_context=stream_context)
        except JobBudgetExceeded as exc:
            return {"error": str(exc)}
        coerced = self._coerce_result(result, schema=schema)
        if not use_api_usage:
            try:
                JobBudgetTracker.record_tokens(
                    session_id,
                    JobBudgetTracker.estimate_tokens(json.dumps(coerced, ensure_ascii=False)),
                )
            except JobBudgetExceeded as exc:
                return {"error": str(exc)}
        return coerced

    def _coerce_result(
        self,
        result: dict[str, Any],
        *,
        schema: type[BaseModel] | None,
    ) -> dict[str, Any]:
        structured = result.get("structured_response")
        if structured is not None:
            data = structured.model_dump() if isinstance(structured, BaseModel) else dict(structured)
            data = normalize_finding_payload(data)
            if _structured_has_content(data):
                if schema:
                    validated = self.guardrails.validate_schema(data, schema)
                    return preserve_planned_tool_calls(data, validated.model_dump())
                return data

        messages = result.get("messages", [])
        if not messages:
            return {"error": "no response"}
        text = extract_message_content(messages[-1].content)
        data = _parse_json_text(text)
        if data is None:
            return {"raw_response": text}

        data = normalize_finding_payload(data)

        if schema:
            try:
                validated = self.guardrails.validate_schema(data, schema)
                return preserve_planned_tool_calls(data, validated.model_dump())
            except SecurityViolation:
                if get_stage() == "dev":
                    return data
                raise
        return self.guardrails.validate_output({"response": json.dumps(data, ensure_ascii=False)})

    def to_deep_agent_subagent(self, defn: AgentDefinition) -> dict[str, Any]:
        return {
            "name": defn.name,
            "description": defn.description,
            "system_prompt": defn.system_prompt,
            "tools": tool_registry.resolve(defn.tools),
        }


@lru_cache
def get_runtime() -> AgentRuntime:
    return AgentRuntime()


# Named AgentRunner registry — mirrors the existing ChatModelProvider/ModelConnector
# pattern (cys_core/llm/__init__.py's _MODEL_CONNECTORS/get_model_connector), which
# already proves per-vendor LLM swapping works via config (LLM_MODEL, e.g.
# "anthropic/claude-sonnet-4" vs "xai/grok-2" vs "openai/gpt-4o" — litellm handles the
# vendor call, zero code change needed). This registry is the equivalent seam one layer
# up: swapping the *agent framework* itself, not just which model vendor it calls. Two
# implementations are registered: "langgraph"/AgentRuntime (default, full middleware
# stack) and "react"/MinimalReactAgentRunner (docs/MSP_BACKLOG.md §56 — a hand-written
# ReAct loop with no LangGraph/middleware dependency, proving the seam with zero new
# framework lock-in). Typed against the AgentRunner Protocol (arun/aresume), not the
# concrete AgentRuntime class, precisely so a non-LangGraph implementation type-checks
# here too.
_DEFAULT_AGENT_RUNNER_NAME = "langgraph"
# `lambda: get_runtime()` rather than the bare function object: this indirection makes
# the registry resolve the module-global `get_runtime` name fresh on every call, so
# `monkeypatch.setattr("cys_core.runtime.agent.get_runtime", fake)` in existing tests
# still takes effect — a directly-bound `get_runtime` reference here would have
# captured the original function object at import time and ignored the monkeypatch.
_AGENT_RUNNERS: dict[str, Callable[[], AgentRunner]] = {
    _DEFAULT_AGENT_RUNNER_NAME: lambda: get_runtime(),
    "react": lambda: MinimalReactAgentRunner(),
}


def configure_agent_runner(name: str, factory: Callable[[], AgentRunner]) -> None:
    """Register a named AgentRunner factory. `factory` is called fresh on every
    `get_agent_runner(name)` lookup — callers wanting a singleton (like the default
    "langgraph" entry does via `get_runtime`'s own `@lru_cache`) should memoize inside
    their own factory."""
    _AGENT_RUNNERS[name] = factory


def get_agent_runner(name: str | None = None) -> AgentRunner:
    runner_name = name or _DEFAULT_AGENT_RUNNER_NAME
    if runner_name not in _AGENT_RUNNERS:
        raise ValueError(f"Unknown agent runner: {runner_name!r} (registered: {sorted(_AGENT_RUNNERS)})")
    return _AGENT_RUNNERS[runner_name]()

from __future__ import annotations

import pytest

from cys_core.application.workers.agent_executor import WorkerAgentExecutor
from cys_core.domain.workers.models import WorkerJob


@pytest.mark.unit
@pytest.mark.asyncio
async def test_agent_executor_passes_stream_context_for_consultant_kernel() -> None:
    captured: dict[str, object] = {}

    class KernelRuntime:
        async def arun(self, name, user_input, **kwargs):
            captured.update(kwargs)
            return {"summary": "ok"}

    executor = WorkerAgentExecutor(runtime=KernelRuntime(), use_run_kernel=True)
    job = WorkerJob(job_id="consultant-job-1", event_id="e1", persona="consultant", tenant_id="default")
    await executor.run(
        job=job,
        sanitized="hello",
        session_id="sess-1",
        sandbox_tools=[],
        investigation_id="eng-1",
        profile_id="cybersec-soc",
        sandbox_id="",
        prior_findings_count=0,
    )
    assert captured.get("stream_context") is not None
    assert captured["stream_context"].engagement_id == "eng-1"
    assert captured["stream_context"].job_id == "consultant-job-1"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_agent_executor_self_refine_max_rounds():
    calls = {"n": 0}

    class Runtime:
        async def arun(self, name, user_input, **kwargs):
            calls["n"] += 1
            if "Critique" in user_input:
                return {"notes": "improve clarity"}
            return {"summary": "revised", "confidence": 0.9}

    executor = WorkerAgentExecutor(runtime=Runtime(), self_refine_max=1)
    job = WorkerJob(job_id="j1", event_id="e1", persona="soc")
    result = await executor.self_refine(job, '{"summary":"draft"}', {"summary": "draft"})
    assert result["summary"] == "revised"
    assert result["self_refine_rounds"] == 1
    assert calls["n"] >= 2

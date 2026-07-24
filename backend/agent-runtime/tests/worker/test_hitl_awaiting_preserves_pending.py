"""Regression: HITL interrupt must not be wiped by empty_finding finalize."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from cys_core.domain.workers.models import PendingHitlAction, WorkerJob, WorkerJobStatus
from cys_core.registry.schemas import schema_registry
from tests.application.workers.factory import build_run_worker_job_for_tests


@pytest.mark.unit
@pytest.mark.asyncio
async def test_hitl_pause_returns_without_mark_failed() -> None:
    """After interrupt(), job_store is AWAITING_APPROVAL — do not empty_finding."""
    runtime = SimpleNamespace(
        arun=AsyncMock(return_value={"raw_response": "I'll use python_sandbox now."})
    )
    registry = SimpleNamespace(
        get=lambda _name: SimpleNamespace(
            schema_name="ConductorStepResult",
            tools=["python_sandbox"],
            skills=[],
            bus_recipients=[],
        )
    )
    pending = PendingHitlAction(
        job_id="gaia-1",
        session_id="worker:gaia_solver:gaia-1",
        persona="gaia_solver",
        tool_name="python_sandbox",
        tool_args={"kwargs": {"code": "print(6*7)"}},
        risk_level="high",
        approval_id="appr-test",
    )
    job_store = MagicMock()
    job_store.get.return_value = SimpleNamespace(
        status=WorkerJobStatus.AWAITING_APPROVAL,
        pending_hitl=pending,
    )
    runner = build_run_worker_job_for_tests(
        runtime=runtime,
        registry=registry,
        job_store=job_store,
    )
    runner._result_validator._schema_registry = SimpleNamespace(
        get=lambda name: schema_registry.get(name) if name else None
    )
    job = WorkerJob(
        job_id="gaia-1",
        event_id="eng-1",
        persona="gaia_solver",
        correlation_id="eng-1",
        payload={"goal": "compute 6*7 via python_sandbox", "phase": "specialist"},
    )

    result = await runner.execute(job, job, "worker:gaia_solver:gaia-1", {})

    assert result.success is True
    job_store.mark_failed.assert_not_called()
    job_store.mark_completed.assert_not_called()

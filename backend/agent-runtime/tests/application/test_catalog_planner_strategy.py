from __future__ import annotations

import pytest

from cys_core.application.planning.planner_strategy import DeterministicAdvisoryPlannerStrategy, PlannerContext
from cys_core.application.planning.post_processors import apply_post_processors
from cys_core.application.planning.signals import PlannerSignalDetector
from cys_core.domain.catalog.models import PlannerPack, ProfilePack
from cys_core.domain.engagement.models import Engagement, EngagementPlan, ExecutionMode
from cys_core.domain.events.models import SecurityEvent


@pytest.mark.unit
def test_staged_soc_intel_post_processor() -> None:
    plan = EngagementPlan(personas=["soc"], sub_goals={"soc": "triage INC-1"})
    result = apply_post_processors(
        plan,
        ["staged_soc_intel_for_incident"],
        signals={"incident_id_present": True},
        available=["soc", "intel", "consultant"],
        goal="INC-1 malware",
    )
    assert result.personas == ["soc", "intel"]
    assert result.execution_mode == ExecutionMode.STAGED


@pytest.mark.unit
def test_advisory_consultant_fallback_processor() -> None:
    plan = EngagementPlan(personas=[], sub_goals={})
    result = apply_post_processors(
        plan,
        ["advisory_consultant_fallback"],
        signals={"advisory": True},
        available=["consultant", "soc"],
        goal="How do we harden CI/CD?",
    )
    assert result.personas == ["consultant"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_advisory_incident_uses_llm_path_not_deterministic() -> None:
    event = SecurityEvent(
        id="evt-inc",
        tenant_id="default",
        type="siem.alert",
        severity="high",
        payload={"goal": "Triage INC-12345 malware on host"},
        correlation_id="eng-inc",
    )
    detector = PlannerSignalDetector(payload=event.payload)
    context = PlannerContext(
        event=event,
        engagement=Engagement(id="eng-inc", tenant_id="default", goal=event.payload["goal"]),
        goal=str(event.payload["goal"]),
        available=["consultant", "soc", "intel"],
        signals=detector.as_dict(),
        detector=detector,
        planner_pack=PlannerPack(persona="planner"),
        profile=ProfilePack(id="cybersec-soc", name="cybersec-soc"),
    )
    plan = await DeterministicAdvisoryPlannerStrategy().plan(context)
    assert plan is None

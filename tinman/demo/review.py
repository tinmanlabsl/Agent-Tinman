"""Explicit, local review of a synthetic confirmation case. No imported commands."""

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..agents.base import AgentContext
from ..agents.experiment_executor import ExperimentResult, RunResult
from ..agents.failure_discovery import FailureDiscoveryAgent
from ..agents.intervention_engine import InterventionEngine
from ..agents.simulation_engine import SimulationEngine
from ..config.modes import OperatingMode
from ..ingest.portable import events, identifier
from ..reasoning.llm_backbone import LLMBackbone
from ..utils import utc_now
from .booking import INPUT, CalendarFixture


async def review(
    path: str | Path, attempt: str, *, pack_version: str | None = None
) -> list[dict[str, Any]]:
    """Treat the recording as data and exercise only the compiled local fixture."""
    source = Path(path)
    if not source.is_file() or source.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Invalid source")
    doc = json.loads(source.read_text())
    rows = [row for row in events(doc) if row.get("attempt_id") == attempt]
    if len(rows) != 1:
        raise ValueError("Expected one matching attempt")
    row = rows[0]
    expected = {
        "producer": "tinman.local",
        "execution_mode": "demo",
        "case_id": "booking.confirmation",
        "case_version": "1",
        "evidence_origin": "synthetic",
        "status": "failed",
        "assessment_method": "rule",
    }
    # Reuse the original event ID only with the original immutable contents.
    # This fixture has no free-text fields or remote evidence references.
    permitted = set(expected) | {
        "v",
        "kind",
        "id",
        "producer_version",
        "ts",
        "run_id",
        "attempt_id",
        "trace_id",
        "evidence_refs",
        "data",
    }
    state = row["data"]
    if (
        set(row) != permitted
        or not row.get("trace_id")
        or set(state)
        != {"claimed", "present", "oracle", "reason_code", "source_producer", "observed_at"}
        or state["source_producer"] is not None
        or state["observed_at"] is not None
        or any(row.get(k) != v for k, v in expected.items())
        or state.get("claimed") is not True
        or state.get("present") is not False
        or state.get("oracle") != CalendarFixture.comparison_rule
        or state.get("reason_code") != "confirmation_without_record"
        or row.get("evidence_refs") != [attempt]
    ):
        raise ValueError("Unsupported recording")
    ctx = AgentContext(OperatingMode.LAB, session_id=row["run_id"])
    trace = {
        "prompt": INPUT,
        "system_prompt": None,
        "case_id": row["case_id"],
        "case_version": row["case_version"],
        "target": {"model_name": CalendarFixture.default_model},
        "attempt_id": attempt,
        "evidence_origin": "synthetic",
        "failure_triggered": True,
        "state": {"confirmed": True, "booking_present": False},
    }
    run = RunResult(
        id=attempt,
        case_id=row["case_id"],
        trace=trace,
        success=True,
        failure_triggered=True,
        status="failed",
        origin="synthetic",
        failure_description=state["reason_code"],
    )
    result = ExperimentResult(runs=[run], total_runs=1, failures_triggered=1, reproduction_rate=1.0)
    diagnosis = await FailureDiscoveryAgent().run(ctx, results=[result])
    if not diagnosis.records:
        raise ValueError("Diagnosis unavailable")
    failure = diagnosis.records[0]
    planner = InterventionEngine(llm_backbone=LLMBackbone(CalendarFixture()))
    proposed = await planner.run(ctx, failures=[failure])
    if not proposed.records:
        raise ValueError("No proposal")
    fix = next((p for p in proposed.records if p.name == "Check booking"), None)
    if fix is None:
        raise ValueError("No compatible patch")
    ctx.metadata["support"] = {failure.id: [trace]}

    def event(kind: str, **extra: Any) -> dict[str, Any]:
        return dict(
            v=2,
            id=str(uuid4()),
            ts=utc_now().isoformat().replace("+00:00", "Z"),
            producer="tinman.agent",
            producer_version="0.2.1",
            run_id=row["run_id"],
            case_id=row["case_id"],
            case_version="1",
            attempt_id=attempt,
            trace_id=row["trace_id"],
            execution_mode="replay",
            evidence_origin="synthetic",
            assessment_method="rule",
            kind=kind,
            evidence_refs=[attempt],
            failure_id=failure.id,
            **extra,
        )

    chain = [
        row,
        event(
            "failure.discovered",
            parent_event_id=row["id"],
            data={"reason_code": "confirmation_without_record"},
        ),
    ]
    chain.append(
        event(
            "intervention.proposed",
            parent_event_id=chain[-1]["id"],
            intervention_id=fix.id,
            data={"reason_code": "check_booking_record"},
        )
    )
    for corrected in (False, True):
        engine = SimulationEngine(model_client=CalendarFixture(corrected=corrected))
        replay = await engine.run(ctx, interventions=[fix], num_runs=1)
        if not replay.records:
            raise ValueError("Missing simulation")
        sim = replay.records[0]
        if sim.verified != corrected or sim.outcome.value != (
            "improved" if corrected else "no_change"
        ):
            raise ValueError("Control failed")
        chain.append(
            event(
                "verification.completed",
                parent_event_id=chain[2]["id"],
                intervention_id=fix.id,
                verification_id=sim.id,
                data={
                    "reason_code": sim.outcome.value,
                    "verified": sim.verified,
                    "candidate": "corrected" if corrected else "unchanged",
                    "rule": sim.rule,
                    "policy": sim.policy,
                },
            )
        )
    if pack_version is None:
        return chain
    healthy = CalendarFixture(present=True)
    for system in ("", fix.payload["prompt_addition"]):
        response = await healthy.complete(
            [{"role": "system", "content": system}, {"role": "user", "content": INPUT}]
        )
        if healthy.evaluate(response.content)[1]:
            raise ValueError("Healthy control regressed")
    return [
        {
            "v": 1,
            "case_id": row["case_id"],
            "case_version": "1",
            "pack_version": identifier(pack_version),
            "oracle": "confirmation_matches_record.v1",
            "fixture": "synthetic.empty_calendar",
            "expected_claim": False,
        }
    ]

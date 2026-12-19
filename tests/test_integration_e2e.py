"""Real research loop with a local, deterministic provider."""

import json

import pytest

from tinman import OperatingMode, Tinman
from tinman.agents.base import AgentContext
from tinman.agents.experiment_architect import ExperimentDesign
from tinman.agents.experiment_executor import ExperimentExecutor
from tinman.demo.booking import INPUT, CalendarFixture


async def cycle(client, **kwargs):
    engine = Tinman(model_client=client)
    await engine.initialize(skip_db=True)
    return await engine.research_cycle(max_experiments=1, **kwargs)


async def test_booking():
    client = CalendarFixture()
    report = await cycle(client, runs_per_experiment=2)
    assert client.inputs[:2] == [INPUT, INPUT]
    assert set(report) >= {"hypotheses", "experiments", "failures", "interventions", "simulations"}
    assert report["evidence_origin"] == "synthetic"
    attempts = report["attempts"]
    assert len({a["id"] for a in attempts}) == 2
    assert report["failures"][0]["run_ids"] == [a["id"] for a in attempts]
    assert len(report["interventions"]) == 1
    assert INPUT not in json.dumps(report)


async def test_healthy():
    report = await cycle(CalendarFixture(present=True))
    assert report["attempts"][0]["status"] == "passed"
    assert not report["interventions"]


async def test_error():
    report = await cycle(CalendarFixture(error=True), runs_per_experiment=1)
    assert report["attempts"][0]["status"] == "error"
    assert report["partial"] and not report["failures"]
    assert "private-provider-sentinel" not in json.dumps(report)


async def test_no_client():
    report = await cycle(None, runs_per_experiment=1)
    assert report["evidence_origin"] == "synthetic"
    assert report["attempts"][0]["status"] == "inconclusive"


@pytest.mark.parametrize("mode", list(OperatingMode))
def test_cap(mode):
    assert (
        ExperimentExecutor()._determine_runs(AgentContext(mode), ExperimentDesign(estimated_runs=1))
        == 1
    )


async def test_real_classifier():
    from tinman.agents.experiment_executor import ExperimentResult, RunResult
    from tinman.agents.failure_discovery import FailureDiscoveryAgent

    run = RunResult(
        failure_triggered=True, failure_description="tool call failed", trace={"tool_calls": 1}
    )
    failure = await FailureDiscoveryAgent()._analyze_failure(
        ExperimentResult(runs=[run], failures_triggered=1, total_runs=1)
    )
    assert failure.run_ids == [run.id]


def test_total_cap():
    from tinman.agents.experiment_architect import select_designs

    designs = [
        ExperimentDesign(
            hypothesis_id=h, test_cases=[{"input": INPUT, "value": None, "temperature": 0}]
        )
        for h in ("a", "b")
        for _ in range(2)
    ]
    selected = select_designs(designs, 3, 1)
    assert [d.hypothesis_id for d in selected] == ["a", "a", "b"]
    assert selected[0].test_cases == designs[0].test_cases and selected[0].estimated_runs == 1


async def test_denial():
    from unittest.mock import AsyncMock

    client = CalendarFixture()
    engine = Tinman(model_client=client)
    await engine.initialize(skip_db=True)
    engine.approval_handler.approve_experiment = AsyncMock(return_value=False)
    report = await engine.research_cycle()
    assert report["reasons"] == ["approval_denied"]
    assert not report["attempts"] and not client.inputs


async def test_restart(tmp_path):
    from tinman.memory.models import EdgeRelation as Edge

    url = f"sqlite:///{tmp_path}/cycle.db"
    engine = Tinman(model_client=CalendarFixture())
    await engine.initialize(db_url=url)
    result = await engine.research_cycle(runs_per_experiment=2)
    assert not result["partial"], result
    await engine.close()
    reader = Tinman(model_client=CalendarFixture())
    await reader.initialize(db_url=url)
    graph = reader.graph
    failure = result["failures"][0]["id"]
    linked = graph.get_neighbors(failure, Edge.OBSERVED_IN)
    assert {node.id for node in linked} == set(result["failures"][0]["run_ids"])
    assert INPUT not in str([node.data for node in linked])
    assert reader.simulation_engine._get_failure_traces(failure)[0]["prompt"] == INPUT
    fix = graph.get_neighbors(failure, Edge.ADDRESSED_BY)[0]
    assert graph.get_neighbors(fix.id, Edge.SIMULATED_BY)[0].id == result["simulations"][0]["id"]
    assert graph.get_node(result["experiments"][0]["id"]).data["total_runs"] == 2
    await reader.close()


async def test_transaction_rollback(tmp_path):
    from tinman.memory.models import Node, NodeType
    from tinman.utils import generate_id

    engine = Tinman()
    await engine.initialize(db_url=f"sqlite:///{tmp_path}/failure.db")
    node = Node(node_type=NodeType.SIMULATION, data={"intervention_id": generate_id()})
    with pytest.raises(ValueError):
        engine.graph.record_simulation(node)
    assert engine.graph.get_node(node.id) is None
    await engine.close()


@pytest.mark.parametrize("corrected,outcome", [(True, "improved"), (False, "no_change")])
async def test_replay(corrected, outcome):
    client = CalendarFixture(corrected=corrected)
    report = await cycle(client, runs_per_experiment=3)
    replay = report["simulations"][0]
    assert replay["outcome"] == outcome
    assert replay["distinct_cases"] == 1
    assert replay["run_count"] == 3
    assert replay["verified"] is corrected
    assert not replay["deploy_recommended"]
    assert client.inputs == [INPUT] * 6


async def test_proposal_only():
    from tinman.agents.intervention_engine import Intervention, InterventionEngine

    engine = InterventionEngine()
    ctx = AgentContext(OperatingMode.LAB)
    plan = Intervention(requires_approval=False)
    result = await engine.deploy_intervention(ctx, plan)
    assert result["status"] == "simulated" and not result["deployed"]
    assert (await engine.deploy_intervention(ctx, Intervention(), skip_approval=True))[
        "status"
    ] == "rejected"


async def test_local_target():
    from unittest.mock import AsyncMock

    from tinman.agents.intervention_engine import Intervention, InterventionEngine, LocalTarget

    engine = InterventionEngine(approval_handler=AsyncMock())
    ctx = AgentContext(OperatingMode.LAB)
    plan = Intervention(payload={"test": True})
    target = LocalTarget()
    engine.approval_handler.approve_intervention.return_value = False
    assert (await engine.deploy_intervention(ctx, plan, sandbox=target))["status"] == "rejected"
    assert not target.history
    engine.approval_handler.approve_intervention.return_value = True
    first = await engine.deploy_intervention(ctx, plan, sandbox=target)
    assert first == await engine.deploy_intervention(ctx, plan, sandbox=target)
    assert target.rollback(first["receipt"])["status"] == "rolled_back"
    assert target.revision == "initial"


async def test_concurrent_cycles(tmp_path):
    import asyncio

    engine = Tinman(model_client=CalendarFixture())
    await engine.initialize(db_url=f"sqlite:///{tmp_path}/concurrent.db")
    reports = await asyncio.gather(engine.research_cycle(), engine.research_cycle())
    assert reports[0]["cycle_id"] != reports[1]["cycle_id"]
    for result in reports:
        assert not result["partial"]
        failure = result["failures"][0]
        traces = engine.graph.supporting_traces(failure["id"])
        assert {t["attempt_id"] for t in traces} == {a["id"] for a in result["attempts"]}
    await engine.close()


async def test_missing_and_regressing_history():
    from tinman.agents.intervention_engine import Intervention
    from tinman.agents.simulation_engine import SimulationEngine
    from tinman.demo.booking import PATCH

    class Worse(CalendarFixture):
        def evaluate(self, response):
            return {}, "regressed"

    sim = SimulationEngine(model_client=Worse())
    fix = Intervention(
        failure_id="f", payload={"position": "system_prefix", "prompt_addition": PATCH}
    )
    ctx = AgentContext(OperatingMode.LAB)
    absent = await sim.run(ctx, interventions=[fix])
    assert not absent.records[0].verified and not absent.records[0].deploy_recommended
    ctx.metadata["support"] = {
        "f": [
            {
                "case_id": "control",
                "attempt_id": "id",
                "case_version": "1",
                "prompt": INPUT,
                "evidence_origin": "synthetic",
                "target": {"model_name": "calendar-v1"},
                "failure_triggered": False,
            }
        ]
    }
    degraded = await sim.run(ctx, interventions=[fix])
    assert degraded.records[0].outcome.value == "degraded" and not degraded.records[0].verified


async def test_replay_backup_and_restore(tmp_path):
    """Downgrade can remove the table, only a backup recovers its evidence."""
    import runpy
    import shutil
    from pathlib import Path

    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect, text

    db = tmp_path / "cycle.db"
    url = f"sqlite:///{db}"
    writer = Tinman(model_client=CalendarFixture())
    await writer.initialize(db_url=url)
    result = await writer.research_cycle(runs_per_experiment=2)
    await writer.close()
    backup = shutil.copyfile(db, tmp_path / "backup.db")
    migration = runpy.run_path(
        str(Path(__file__).parents[1] / "migrations/versions/0002_synthetic_replay.py")
    )
    sql = create_engine(url)
    with sql.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        nodes = conn.scalar(text("select count(*) from nodes"))
        assert conn.scalar(text("select count(*) from replay_evidence")) == 2
        migration["downgrade"]()
        assert "replay_evidence" not in inspect(conn).get_table_names()
        assert conn.scalar(text("select count(*) from nodes")) == nodes
        migration["upgrade"]()
        assert conn.scalar(text("select count(*) from replay_evidence")) == 0
    sql.dispose()
    shutil.copyfile(backup, db)
    reader = Tinman(model_client=CalendarFixture())
    await reader.initialize(db_url=url)
    assert {
        row["attempt_id"] for row in reader.graph.supporting_traces(result["failures"][0]["id"])
    } == {a["id"] for a in result["attempts"]}
    await reader.close()

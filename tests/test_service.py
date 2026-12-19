import asyncio

import httpx
import pytest

from tinman.core.risk_evaluator import ActionType
from tinman.service import create_app, get_tinman_service


@pytest.mark.parametrize("decision", ["approved", "rejected"])
async def test_decision(tmp_path, monkeypatch, decision):
    monkeypatch.setenv("TINMAN_APPROVAL_TOKEN", "local-test")
    monkeypatch.setenv("TINMAN_APPROVAL_AUDIT", str(tmp_path / "audit.db"))
    monkeypatch.setenv("TINMAN_DATABASE_URL", f"sqlite:///{tmp_path}/service.db")
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://local"
        ) as client,
    ):
        engine = get_tinman_service()
        assert engine
        task = asyncio.create_task(
            engine.approval_handler.request_approval(
                ActionType.CONFIG_CHANGE,
                "test",
                details={"target": "fixture"},
                force_approval=True,
                timeout_seconds=5,
            )
        )
        await asyncio.sleep(0.01)
        headers = {"Authorization": "Bearer local-test"}
        pending = await client.get("/approvals/pending", headers=headers)
        row = pending.json()["approvals"][0]
        path = "/approvals/" + row["id"] + "/decide"
        body = {"decision": decision, "decided_by": "untrusted"}
        assert (await client.post(path, json=body)).status_code == 401
        first = await client.post(path, json=body, headers=headers)
        assert first.status_code == 200, first.text
        assert await task is (decision == "approved")
        assert (
            first.json()["receipt"]
            == (await client.post(path, json=body, headers=headers)).json()["receipt"]
        )
        body["decision"] = "rejected" if decision == "approved" else "approved"
        assert (await client.post(path, json=body, headers=headers)).status_code == 409
        assert not engine.get_pending_approvals()


async def test_no_provider(monkeypatch, tmp_path):
    monkeypatch.setenv("TINMAN_DATABASE_URL", f"sqlite:///{tmp_path}/service.db")
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://local"
        ) as client,
    ):
        assert (await client.get("/status")).json()["evidence_origin"] == "synthetic"
        assert (
            await client.post("/research/cycle", json={"source": "observed"})
        ).status_code == 409
        report = (
            await client.post(
                "/research/cycle", json={"runs_per_experiment": 1, "max_experiments": 1}
            )
        ).json()
        assert report["partial"] and report["attempt_count"] == 1 and not report["success"]


async def test_expiry_and_stale_binding(monkeypatch, tmp_path):
    from datetime import timedelta

    from fastapi import HTTPException

    from tinman import Tinman
    from tinman.core.approval_handler import ApprovalContext
    from tinman.service.decisions import Decisions

    monkeypatch.setenv("TINMAN_APPROVAL_TOKEN", "local-test")
    monkeypatch.setenv("TINMAN_APPROVAL_AUDIT", str(tmp_path / "audit.db"))
    engine = Tinman()
    broker = Decisions(engine)
    ctx = ApprovalContext()
    task = asyncio.create_task(broker.wait(ctx))
    await asyncio.sleep(0)
    ctx.action_details["target"] = "changed"
    with pytest.raises(HTTPException):
        broker.decide(ctx.id, "op", "approved", None)
    ctx.action_details.clear()
    ctx.created_at -= timedelta(days=1)
    with pytest.raises(HTTPException):
        broker.decide(ctx.id, "op", "approved", None)
    broker.close()
    assert await task is False
    broker = Decisions(engine)
    with pytest.raises(HTTPException):
        broker.decide(ctx.id, "op", "approved", None)
    broker.close()


@pytest.mark.parametrize(
    "scenario", ["approved", "rejected", "timeout", "plan_changed", "target_changed"]
)
async def test_bound_local_write(monkeypatch, tmp_path, scenario):
    from tinman.agents.base import AgentContext
    from tinman.agents.intervention_engine import Intervention, InterventionEngine, LocalTarget
    from tinman.config.modes import OperatingMode

    monkeypatch.setenv("TINMAN_APPROVAL_TOKEN", "local-test")
    monkeypatch.setenv("TINMAN_APPROVAL_AUDIT", str(tmp_path / "audit.db"))
    monkeypatch.setenv("TINMAN_DATABASE_URL", f"sqlite:///{tmp_path}/service.db")
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://local",
            headers={"Authorization": "Bearer local-test"},
        ) as client,
    ):
        handler = get_tinman_service().approval_handler
        runner = InterventionEngine(approval_handler=handler)
        plan = Intervention(name="fixture", payload={"value": "first"})
        target = LocalTarget()
        task = asyncio.create_task(
            runner.deploy_intervention(
                AgentContext(OperatingMode.LAB),
                plan,
                sandbox=target,
                approval_timeout=1 if scenario == "timeout" else 10,
            )
        )
        for _ in range(100):
            if app.state.decisions.pending or task.done():
                break
            await asyncio.sleep(0.005)
        if task.done():
            pytest.fail(str(await task))
        (key,) = app.state.decisions.pending
        path = f"/approvals/{key}/decide"
        body = {"decision": "rejected" if scenario == "rejected" else "approved"}
        if scenario == "plan_changed":
            plan.payload["value"] = "second"
        if scenario == "target_changed":
            target.revision = "concurrent"
        if scenario != "timeout":
            resp = await client.post(path, json=body)
            assert resp.status_code == 200, resp.text
            retry = await client.post(path, json=body)
            assert retry.json()["receipt"] == resp.json()["receipt"]
        result = await asyncio.wait_for(task, 2)
        assert not result["deployed"]
        assert result["applied"] is (scenario == "approved")
        assert len(target.history) == int(scenario == "approved")
        if scenario == "timeout":
            assert (await client.post(path, json=body)).status_code == 404
        assert not app.state.decisions.pending


@pytest.mark.parametrize("scenario", ["conflict", "audit_failure"])
async def test_one_durable_decision(monkeypatch, tmp_path, scenario):
    from tinman.agents.base import AgentContext
    from tinman.agents.intervention_engine import Intervention, InterventionEngine, LocalTarget
    from tinman.config.modes import OperatingMode

    monkeypatch.setenv("TINMAN_APPROVAL_TOKEN", "local-test")
    monkeypatch.setenv("TINMAN_APPROVAL_AUDIT", str(tmp_path / "audit.db"))
    monkeypatch.setenv("TINMAN_DATABASE_URL", f"sqlite:///{tmp_path}/service.db")
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://local",
            headers={"Authorization": "Bearer local-test"},
        ) as client,
    ):
        decisions = app.state.decisions
        runner = InterventionEngine(approval_handler=get_tinman_service().approval_handler)
        target = LocalTarget()
        task = asyncio.create_task(
            runner.deploy_intervention(
                AgentContext(OperatingMode.LAB),
                Intervention(name="local"),
                sandbox=target,
                approval_timeout=4,
            )
        )
        for _ in range(100):
            if decisions.pending or task.done():
                break
            await asyncio.sleep(0.005)
        (key,) = decisions.pending
        path = f"/approvals/{key}/decide"
        if scenario == "audit_failure":
            decisions.db.execute("PRAGMA query_only=ON")
            assert (await client.get("/ready")).status_code == 503
            resp = await client.post(path, json={"decision": "approved"})
            assert resp.status_code == 503 and "sqlite" not in resp.text.lower()
            assert not (await asyncio.wait_for(task, 1))["applied"]
            assert not target.history
            assert decisions.db.execute("SELECT COUNT(*) FROM decisions").fetchone() == (0,)
        else:
            opts = ["approved", "rejected"]
            choices = await asyncio.gather(*(client.post(path, json={"decision": d}) for d in opts))
            assert sorted(x.status_code for x in choices) == [200, 409]
            winning = next(i for i, resp in enumerate(choices) if resp.status_code == 200)
            result = await task
            assert result["applied"] is (opts[winning] == "approved")
            assert len(target.history) == int(result["applied"])
            assert decisions.db.execute("SELECT decision FROM decisions").fetchall() == [
                (opts[winning],)
            ]
            receipt = choices[winning].json()["receipt"]
    if scenario == "conflict":
        app = create_app()
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://local",
                headers={"Authorization": "Bearer local-test"},
            ) as client,
        ):
            response = await client.post(path, json={"decision": opts[winning]})
            assert response.json()["receipt"] == receipt
            assert not app.state.decisions.pending


@pytest.mark.parametrize("mode", ["production", "invalid-mode"])
async def test_reject_invalid_service_configuration(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("TINMAN_DATABASE_URL", f"sqlite:///{tmp_path}/service.db")
    monkeypatch.setenv("TINMAN_MODE", mode)
    monkeypatch.delenv("TINMAN_APPROVAL_TOKEN", raising=False)
    app = create_app()
    with pytest.raises(RuntimeError):
        async with app.router.lifespan_context(app):
            pass


async def test_service_authority_and_readiness(tmp_path, monkeypatch):
    from sqlalchemy import text

    monkeypatch.setenv("TINMAN_DATABASE_URL", f"sqlite:///{tmp_path}/service.db")
    monkeypatch.setenv("TINMAN_APPROVAL_TOKEN", "local-test")
    app = create_app()
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://local"
        ) as client,
    ):
        assert (await client.get("/ready")).status_code == 200
        assert (await client.get("/status")).status_code == 401
        assert (await client.post("/research/cycle", json={})).status_code == 401
        assert (await client.post("/discuss", json={"message": "test"})).status_code == 401
        assert (
            await client.get("/status", headers={"Authorization": "Bearer local-test"})
        ).status_code == 200
        resp = await client.get("/live", headers={"Origin": "https://unrelated.invalid"})
        assert "access-control-allow-origin" not in resp.headers
        with get_tinman_service().db.engine.begin() as conn:
            conn.execute(text("DROP TABLE replay_evidence"))
        assert (await client.get("/ready")).status_code == 503
        assert (await client.get("/live")).status_code == 200

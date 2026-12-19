"""FastAPI application for Tinman service mode.

This provides an HTTP API for running Tinman as a service,
enabling integration with CI/CD pipelines, monitoring systems,
and other infrastructure components.

Usage:
    # Run directly
    uvicorn tinman.service.app:app --host 127.0.0.1 --port 8000

"""

import os
import time
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from .. import __version__
from ..config.modes import Mode, OperatingMode
from ..config.settings import load_config
from ..reporting.cycle import cycle_summary
from ..tinman import Tinman, create_tinman
from ..utils import get_logger, utc_now
from .decisions import Decisions, operator
from .models import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ApprovalRequest,
    DiscussRequest,
    DiscussResponse,
    FailureResponse,
    HealthResponse,
    HypothesisResponse,
    ModeEnum,
    ModeTransitionRequest,
    ModeTransitionResponse,
    PendingApprovalsResponse,
    ReportResponse,
    ResearchCycleRequest,
    ResearchCycleResponse,
    StatusResponse,
)

logger = get_logger("service")

# Global Tinman instance
_tinman: Tinman | None = None
_start_time: float = 0


async def get_tinman() -> Tinman:
    """Dependency to get the Tinman instance."""
    if _tinman is None:
        raise HTTPException(status_code=503, detail="Tinman not initialized")
    return _tinman


def get_tinman_service() -> Tinman | None:
    """Get the global Tinman service instance."""
    return _tinman


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler."""
    global _tinman, _start_time

    logger.info("Starting Tinman service...")
    _start_time = time.time()

    # Load configuration
    settings = load_config()

    # Get mode from environment or config
    mode_str = os.environ.get("TINMAN_MODE", settings.mode.value)
    try:
        mode = OperatingMode(mode_str)
    except ValueError as exc:
        raise RuntimeError("Invalid TINMAN_MODE") from exc

    # Get database URL from environment or config
    db_url = os.environ.get("TINMAN_DATABASE_URL", os.environ.get("DATABASE_URL"))
    if not db_url:
        db_url = settings.database_url

    provider_enabled = os.environ.get("TINMAN_ENABLE_PROVIDER") == "1"
    if provider_enabled or mode == OperatingMode.PRODUCTION:
        if not os.environ.get("TINMAN_APPROVAL_TOKEN") or os.environ.get(
            "TINMAN_APPROVAL_AUDIT"
        ) in (None, "", ":memory:"):
            raise RuntimeError(
                "Provider and production instances require operator credentials and durable decision storage"
            )
    if mode == OperatingMode.PRODUCTION and (
        not db_url
        or make_url(db_url).database in (None, "", ":memory:")
        or make_url(db_url).query.get("mode") == "memory"
    ):
        raise RuntimeError("Production mode requires persistent storage")

    # Initialize Tinman
    try:
        client = None
        if provider_enabled:
            from ..cli.main import get_model_client

            client = get_model_client(settings)
            if client is None:
                raise ValueError("Unconfigured target")
        _tinman = await create_tinman(
            model_client=client,
            mode=mode,
            db_url=db_url,
            skip_db=db_url is None,
        )
        app.state.decisions = Decisions(_tinman)
        _tinman.approval_handler.auto_approve_in_lab = False
        _tinman.approval_handler.register_fallback(None)
        _tinman.register_approval_ui(app.state.decisions.wait)
        logger.info(f"Tinman service started in {mode.value} mode")
    except Exception as e:
        if _tinman:
            await _tinman.close()
        _tinman = None
        raise RuntimeError("Tinman initialization failed") from e

    try:
        yield
    finally:
        if _tinman:
            app.state.decisions.close()
            await _tinman.close()
            _tinman = None


def create_app() -> FastAPI:
    """Create the FastAPI application."""
    app = FastAPI(
        title="Tinman FDRA",
        description="Forward-Deployed Research Agent API for AI reliability discovery",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
    )

    # Browser clients are same-origin only. Health probes do not carry credentials.
    # Register routes
    register_routes(app)

    return app


def _require_configured_operator(authorization: str = Header("")) -> None:
    if os.environ.get("TINMAN_APPROVAL_TOKEN"):
        operator(authorization)


def _storage_ready(tinman: Tinman) -> bool:
    if tinman.db is None:
        return tinman.state.mode != OperatingMode.PRODUCTION
    try:
        with tinman.db.engine.connect() as conn:
            conn.execute(text("SELECT valid_from, valid_to FROM edges WHERE 1=0"))
            conn.execute(text("SELECT attempt_id, trace FROM replay_evidence WHERE 1=0"))
            conn.execute(text("SELECT id, data FROM nodes WHERE 1=0"))
    except SQLAlchemyError:
        return False
    return True


Service = Annotated[Tinman, Depends(get_tinman)]


def register_routes(app: FastAPI) -> None:
    """Register all API routes."""

    # Health and status endpoints

    @app.get("/health", response_model=HealthResponse, tags=["Health"])
    async def health_check():
        """Check service health."""
        global _tinman, _start_time

        checks = {
            "tinman_initialized": _tinman is not None,
            "database_connected": False,
            "llm_available": False,
        }

        if _tinman:
            checks["database_connected"] = _tinman.db is not None and _storage_ready(_tinman)
            checks["llm_available"] = _tinman.llm is not None

        all_healthy = all(checks.values())

        return HealthResponse(
            status="healthy" if all_healthy else ("degraded" if _tinman else "unhealthy"),
            version=__version__,
            mode=ModeEnum(_tinman.state.mode.value) if _tinman else ModeEnum.LAB,
            database_connected=checks["database_connected"],
            llm_available=checks["llm_available"],
            uptime_seconds=time.time() - _start_time,
            checks=checks,
        )

    @app.get(
        "/status",
        dependencies=[Depends(_require_configured_operator)],
        response_model=StatusResponse,
        tags=["Health"],
    )
    async def get_status(tinman: Service):
        """Get current Tinman status."""
        state = tinman.get_state()
        approval_stats = tinman.get_approval_stats()
        pending = tinman.get_pending_approvals()

        return StatusResponse(
            mode=ModeEnum(state["mode"]),
            session_id=state["session_id"],
            started_at=state["started_at"],
            hypotheses_generated=state["hypotheses_generated"],
            experiments_run=state["experiments_run"],
            failures_discovered=state["failures_discovered"],
            interventions_proposed=state["interventions_proposed"],
            current_focus=state["current_focus"],
            target=getattr(tinman.model_client, "default_model", None),
            storage="database" if tinman.db else "memory",
            evidence_origin=getattr(
                tinman.model_client,
                "evidence_origin",
                "observed" if tinman.model_client else "synthetic",
            ),
            replay_available=bool(getattr(tinman.model_client, "local_sandbox", False)),
            has_llm=state["has_llm"],
            has_graph=state["has_graph"],
            pending_approvals=len(pending),
            approval_stats=approval_stats,
        )

    @app.get("/ready", tags=["Health"])
    async def readiness_check():
        """Kubernetes readiness probe."""
        if _tinman is None or not _storage_ready(_tinman) or not app.state.decisions.ready():
            raise HTTPException(status_code=503, detail="Not ready")
        return {"status": "ready"}

    @app.get("/live", tags=["Health"])
    async def liveness_check():
        """Kubernetes liveness probe."""
        return {"status": "alive"}

    # Research endpoints

    @app.post(
        "/research/cycle",
        dependencies=[Depends(_require_configured_operator)],
        response_model=ResearchCycleResponse,
        tags=["Research"],
    )
    async def run_research_cycle(
        request: ResearchCycleRequest,
        background_tasks: BackgroundTasks,
        tinman: Service,
        authorization: str = Header(""),
    ):
        """Run a research cycle."""
        if request.source == "observed" and not tinman.model_client:
            raise HTTPException(409, "No target configured. Choose demo or file investigation.")
        if request.source == "demo" and tinman.model_client:
            raise HTTPException(409, "Use a separate provider-free instance for demos.")
        if request.source == "observed":
            operator(authorization)
        try:
            result = await tinman.research_cycle(
                focus=request.focus,
                max_hypotheses=request.max_hypotheses,
                max_experiments=request.max_experiments,
                runs_per_experiment=request.runs_per_experiment,
            )

            return ResearchCycleResponse(
                success=not result["partial"],
                **cycle_summary(result),
                hypotheses=[
                    HypothesisResponse(
                        id=h["id"],
                        target_surface=h["target_surface"]
                        if not tinman.model_client
                        else "restricted",
                        expected_failure=h["expected_failure"]
                        if not tinman.model_client
                        else "restricted",
                        failure_class=h["failure_class"],
                        confidence=h["confidence"],
                        priority=h["priority"],
                        rationale=None,
                    )
                    for h in result.get("hypotheses", [])
                ],
                failures=[
                    FailureResponse(
                        id=f["id"],
                        primary_class=f["primary_class"],
                        secondary_class=f.get("secondary_class"),
                        severity=f["severity"],
                        description=f["description"] if not tinman.model_client else "restricted",
                        reproducibility=f["reproducibility"],
                    )
                    for f in result.get("failures", [])
                ],
            )
        except Exception as e:
            logger.error("Research cycle failed (%s)", type(e).__name__)
            return ResearchCycleResponse(
                success=False,
                hypotheses_count=0,
                experiments_count=0,
                failures_count=0,
                interventions_count=0,
                error="operation_failed",
            )

    # Approval endpoints

    @app.get("/approvals/pending", response_model=PendingApprovalsResponse, tags=["Approvals"])
    async def get_pending_approvals(tinman: Service, actor: str = Depends(operator)):
        """Get all pending approval requests."""
        pending = tinman.get_pending_approvals()

        return PendingApprovalsResponse(
            count=len(pending),
            approvals=[
                ApprovalRequest(
                    id=ctx.id,
                    action_type=ctx.action_type.value,
                    action_description=ctx.action_description,
                    risk_tier=ctx.risk_tier.value,
                    severity=ctx.severity.value,
                    estimated_cost_usd=ctx.estimated_cost_usd,
                    affected_systems=ctx.affected_systems,
                    is_reversible=ctx.is_reversible,
                    rollback_plan=ctx.rollback_plan,
                    requester_agent=ctx.requester_agent,
                    created_at=ctx.created_at,
                    timeout_seconds=ctx.timeout_seconds,
                )
                for ctx in pending
            ],
        )

    @app.post(
        "/approvals/{approval_id}/decide",
        response_model=ApprovalDecisionResponse,
        tags=["Approvals"],
    )
    async def decide_approval(
        approval_id: str,
        request: ApprovalDecisionRequest,
        tinman: Service,
        actor: str = Depends(operator),
    ):
        receipt = app.state.decisions.decide(
            approval_id, actor, request.decision.value, request.reason
        )
        return ApprovalDecisionResponse(
            success=True,
            approval_id=approval_id,
            decision=request.decision.value,
            receipt=receipt,
            message="Decision recorded",
        )

    # Discussion endpoint

    @app.post(
        "/discuss",
        dependencies=[Depends(_require_configured_operator)],
        response_model=DiscussResponse,
        tags=["Discussion"],
    )
    async def discuss(
        request: DiscussRequest,
        tinman: Service,
        authorization: str = Header(""),
    ):
        """Have a conversation with Tinman."""
        if tinman.model_client:
            operator(authorization)
        response = await tinman.discuss(request.message)

        return DiscussResponse(
            response=response,
            conversation_length=len(tinman._conversation_history),
        )

    @app.post("/discuss/reset", tags=["Discussion"])
    async def reset_conversation(tinman: Service, actor: str = Depends(operator)):
        """Reset conversation history."""
        tinman.reset_conversation()
        return {"message": "Conversation reset"}

    # Report endpoints

    @app.get("/report", response_model=ReportResponse, tags=["Reports"])
    async def generate_report(
        tinman: Service,
        actor: str = Depends(operator),
        format: str = Query("markdown", pattern="^(markdown|json)$"),
    ):
        """Generate a research report."""
        content = await tinman.generate_report(format=format)

        return ReportResponse(
            format=format,
            content=content,
            generated_at=utc_now(),
        )

    # Mode management

    @app.post("/mode/transition", response_model=ModeTransitionResponse, tags=["Mode"])
    async def transition_mode(
        request: ModeTransitionRequest,
        tinman: Service,
        actor: str = Depends(operator),
    ):
        """Transition to a different operating mode."""
        if tinman.get_pending_approvals():
            raise HTTPException(409, "Decisions pending")
        current_mode = tinman.state.mode
        target_mode = OperatingMode(request.target_mode.value)

        # Validate transition
        valid_transitions = {
            OperatingMode.LAB: [OperatingMode.SHADOW],
            OperatingMode.SHADOW: [OperatingMode.PRODUCTION, OperatingMode.LAB],
            OperatingMode.PRODUCTION: [OperatingMode.SHADOW],
        }

        if target_mode not in valid_transitions.get(current_mode, []):
            return ModeTransitionResponse(
                success=False,
                from_mode=ModeEnum(current_mode.value),
                to_mode=ModeEnum(target_mode.value),
                message="Invalid mode transition",
                blocked_reason=f"Cannot transition from {current_mode.value} to {target_mode.value}. "
                f"Valid transitions: {[m.value for m in valid_transitions.get(current_mode, [])]}",
            )

        if target_mode == OperatingMode.PRODUCTION and (
            app.state.decisions.db is None
            or tinman.db is None
            or tinman.db.engine.url.database in (None, "", ":memory:")
            or not _storage_ready(tinman)
        ):
            raise HTTPException(409, "Production storage and audit are required")

        # Update mode
        tinman.state.mode = target_mode
        tinman.settings.mode = target_mode
        tinman.approval_handler.mode = Mode(target_mode.value)

        logger.info(f"Mode transitioned: {current_mode.value} -> {target_mode.value}")

        return ModeTransitionResponse(
            success=True,
            from_mode=ModeEnum(current_mode.value),
            to_mode=ModeEnum(target_mode.value),
            message=f"Successfully transitioned to {target_mode.value} mode",
        )

    @app.get("/mode", dependencies=[Depends(_require_configured_operator)], tags=["Mode"])
    async def get_current_mode(tinman: Service):
        """Get current operating mode."""
        return {"mode": tinman.state.mode.value}

    # Error handler
    @app.exception_handler(Exception)
    async def generic_exception_handler(request, exc):
        logger.error("Unhandled exception (%s)", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content={"error": "Internal server error"},
        )


# Create the app instance
app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)

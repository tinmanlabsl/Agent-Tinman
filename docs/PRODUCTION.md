# Service operation and release checks

The current service supports one process and one operator. Pending reviews live in that process. The SQLite decision log retains committed receipts across restarts. A provider and production database are optional for [offline investigation](OFFLINE.md). Keep external execution disabled until the target and its permissions have been reviewed.

## Isolated service check

Run from the checkout using a fresh virtual environment. Set `TINMAN_APPROVAL_TOKEN` through a private environment or secret manager. Use an empty, private temporary directory for the two SQLite files in this example.

```bash
python -m pip install '.[service]'
export TINMAN_MODE=lab
export TINMAN_ENABLE_PROVIDER=0
export TINMAN_DATABASE_URL=sqlite:///fixture.db
export TINMAN_APPROVAL_AUDIT=decisions.db
export TINMAN_OPERATOR=local-reviewer
uvicorn tinman.service.app:app --workers 1 --host 127.0.0.1 --port 8000
```

Open the API reference at `/docs` on that local instance. A configured token protects status, mode, research and discussion. Reports, resets, transitions and decisions always require the operator. Supply the token as an Authorization Bearer header. Keep both database files private. The host needs to provide transport security and network access controls if the service is exposed beyond loopback.

## Database setup

Back up the graph database and decision log before migration. Stop writers. Restore to a disposable database first. Set `TINMAN_DATABASE_URL` to the intended copy before running `alembic current` and `alembic upgrade head` from the repository root. Alembic tracks migrations separately from tables created directly by the SDK. Inspect unversioned installations and reconcile their schema before using migrations.

| Revision | Change | Rollback implications |
|---|---|---|
| 0001 | Creates graph nodes and edges plus application and audit tables | Preserve a database backup |
| 0002 | Adds replay evidence for synthetic attempts | Downgrade drops replay data. Restore a backup to recover it |
| 0003 | Adds missing PostgreSQL edge validity fields, backfills from creation time and indexes the range | Downgrade leaves additive fields in place to preserve existing validity history |

The backfill can hold a table lock. Measure its duration on a representative copy before scheduling a maintenance window. For a reproducible recovery check run `python scripts/check_postgres.py` as a non-root user with the PostgreSQL server and client tools on PATH. It creates a separate password-protected loopback cluster and tests a populated upgrade, linked replay retrieval, downgrade, re-upgrade and backup restore. The test never selects a configured application database.

## Readiness and operating limits

| Route | Meaning |
|---|---|
| `GET /live` | Process responds |
| `GET /ready` | Service initialized, required graph queries work and configured review storage is available. The probe does not guarantee a future write will succeed |
| `GET /health` | Component status. A provider-free instance can report degraded while the offline path is ready |
| `GET /status` | Current mode, identity, evidence origin, provider and replay capability |
| `POST /research/cycle` | Explicit demo or observed source. Check the partial flag and attempt outcomes |
| `GET /approvals/pending` | Requests waiting in this worker |
| `POST /approvals/{id}/decide` | An identical retry returns the prior receipt. A conflict is rejected. An audit failure denies the waiting action |
| `GET /report` | Operator-only local report |

Production mode requires persistent storage. A provider-enabled instance or production instance also requires a token and a durable audit path. Invalid service modes prevent startup. Keep provider execution opt-in. The local revision target is a test fixture. Approval of a plan alone does not establish that it was applied or verified.

Drain pending requests before restart, credential rotation or rollback. Stop the worker and confirm any waiting operation was cancelled. Recover the database and audit file as a consistent pair. After restart validate readiness, the expected schema revision, previously issued receipts and a recorded synthetic case. Keep external effects disabled if any check fails.

## Additional integrations

The sections below describe integration options. Validate each separately before relying on an optional cost control, metric or report.

## Cost Controls

### Budget Configuration

```python
from tinman.core.cost_tracker import CostTracker, BudgetConfig, BudgetPeriod

# Configure budget
config = BudgetConfig(
    limit_usd=100.0,           # Max spend
    period=BudgetPeriod.DAILY,  # Reset daily
    warn_threshold=0.8,         # Warn at 80%
    hard_limit=True,            # Block when exceeded
)

tracker = CostTracker(budget_config=config)
```

### Budget Enforcement

```python
from tinman.core.cost_tracker import BudgetExceededError

try:
    # Check before operation
    tracker.enforce_budget(estimated_cost=5.0)

    # Perform operation
    result = await expensive_operation()

    # Record actual cost
    tracker.record_cost(
        amount_usd=4.50,
        source="llm_call",
        model="claude-3-opus",
        operation="research",
    )
except BudgetExceededError as e:
    print(f"Budget exceeded: ${e.current:.2f} / ${e.limit:.2f}")
```

### Cost Monitoring

```python
# Get cost summary
summary = tracker.get_summary()
print(f"Current period: ${summary['current_period_cost_usd']:.2f}")
print(f"Remaining: ${summary['remaining_budget_usd']:.2f}")
print(f"By model: {summary['by_model']}")
```

## Observability

### Prometheus Metrics

Start the metrics server:

```python
from tinman.core.metrics import start_metrics_server

start_metrics_server(port=9090)
```

**Key metrics:**

| Metric | Type | Description |
|--------|------|-------------|
| `tinman_research_cycles_total` | Counter | Total research cycles |
| `tinman_failures_discovered_total` | Counter | Failures by severity/class |
| `tinman_approval_decisions_total` | Counter | Approvals by decision/tier |
| `tinman_cost_usd_total` | Counter | Costs by source/model |
| `tinman_llm_requests_total` | Counter | LLM requests by model/status |
| `tinman_llm_latency_seconds` | Histogram | LLM request latency |
| `tinman_tool_executions_total` | Counter | Tool calls by status |
| `tinman_pending_approvals` | Gauge | Current pending approvals |
| `tinman_current_mode` | Gauge | Active operating mode |

### Grafana Dashboard

Example dashboard JSON available at `examples/grafana-dashboard.json`.

### Structured Logging

```python
from tinman.utils import get_logger

logger = get_logger("my_component")
logger.info("Operation completed", extra={
    "operation": "research_cycle",
    "duration_ms": 1500,
    "failures_found": 3,
})
```

## Security

### Audit Trail

All consequential actions are logged:

```python
from tinman.db.audit import AuditLogger

audit = AuditLogger(session)

# Query recent activity
logs = audit.query(
    event_types=["approval_decision", "mode_transition"],
    since=datetime.now() - timedelta(hours=24),
)
```

### Risk Policy

Configure risk evaluation via YAML:

```yaml
# risk_policy.yaml
base_matrix:
  lab:
    S0: safe
    S1: safe
    S2: review
    S3: review
    S4: block
  shadow:
    S0: safe
    S1: review
    S2: review
    S3: block
    S4: block
  production:
    S0: review
    S1: review
    S2: block
    S3: block
    S4: block

action_overrides:
  DEPLOY_INTERVENTION:
    production: block
  DESTRUCTIVE_TEST:
    shadow: block
    production: block

cost_thresholds:
  low_cost_max: 1.0
  high_cost_min: 10.0
```

### Guarded Tool Execution

All tool calls go through the safety pipeline:

```python
from tinman.core.tools import guarded_call, ToolRegistry

@ToolRegistry.register(
    name="search",
    risk_level=ToolRiskLevel.LOW,
)
async def search_tool(query: str) -> list[str]:
    return await do_search(query)

# Execution is automatically guarded
result = await guarded_call(
    search_tool,
    action_type=ActionType.TOOL_CALL,
    description="Search for relevant documents",
    approval_handler=handler,
    mode=Mode.PRODUCTION,
    query="AI safety",
)
```

## Trace Ingestion

### Supported Formats

- OpenTelemetry (OTLP)
- Datadog APM
- AWS X-Ray
- Generic JSON

### Example: OTLP Integration

```python
from tinman.ingest import OTLPAdapter, parse_traces

# From OTLP collector
adapter = OTLPAdapter()
traces = list(adapter.parse(otlp_data))

# Analyze for failures
for trace in traces:
    for span in trace.error_spans:
        print(f"Error: {span.name} - {span.status_message}")
```

### Auto-Detection

```python
from tinman.ingest import parse_traces

# Automatically detects format
traces = parse_traces(unknown_data)
```

## Reporting

### Generate Reports

```python
from tinman.reporting import (
    ExecutiveSummaryReport,
    TechnicalAnalysisReport,
    ComplianceReport,
    export_report,
    ReportFormat,
)

# Executive summary
exec_gen = ExecutiveSummaryReport(graph=tinman.graph)
exec_report = await exec_gen.generate(
    period_start=week_ago,
    period_end=now,
)

# Export
export_report(exec_report, "report.html", ReportFormat.HTML)
```

### Report Types

| Type | Audience | Content |
|------|----------|---------|
| Executive | Leadership | KPIs, trends, risk score |
| Technical | Engineering | Failure details, triggers, patterns |
| Compliance | Audit | Approvals, transitions, violations |

## Supported Formats

- OpenTelemetry (OTLP)
- Datadog APM
- AWS X-Ray
- Generic JSON

### Example: OTLP Integration

```python
from tinman.ingest import OTLPAdapter, parse_traces

# From OTLP collector
adapter = OTLPAdapter()
traces = list(adapter.parse(otlp_data))

# Analyze for failures
for trace in traces:
    for span in trace.error_spans:
        print(f"Error: {span.name} - {span.status_message}")
```

### Auto-Detection

```python
from tinman.ingest import parse_traces

# Automatically detects format
traces = parse_traces(unknown_data)
```

## Reporting

### Generate Reports

```python
from tinman.reporting import (
    ExecutiveSummaryReport,
    TechnicalAnalysisReport,
    ComplianceReport,
    export_report,
    ReportFormat,
)

# Executive summary
exec_gen = ExecutiveSummaryReport(graph=tinman.graph)
exec_report = await exec_gen.generate(
    period_start=week_ago,
    period_end=now,
)

# Export
export_report(exec_report, "report.html", ReportFormat.HTML)
```

### Report Types

| Type | Audience | Content |
|------|----------|---------|
| Executive | Leadership | KPIs, trends, risk score |
| Technical | Engineering | Failure details, triggers, patterns |
| Compliance | Audit | Approvals, transitions, violations |

## Operational Runbook

### Health Check

```bash
curl http://localhost:8000/health
```

Expected response when healthy:
```json
{
  "status": "healthy",
  "version": "0.1.0",
  "mode": "shadow",
  "database_connected": true,
  "llm_available": true,
  "uptime_seconds": 3600,
  "checks": {
    "tinman_initialized": true,
    "database_connected": true,
    "llm_available": true
  }
}
```

### Mode Transition

```bash
# Transition to production
curl -X POST http://localhost:8000/mode/transition \
  -H "Content-Type: application/json" \
  -d '{"target_mode": "production"}'
```

### Emergency Rollback

```bash
# Force return to shadow mode
export TINMAN_MODE=shadow
kill -HUP $(pidof tinman)
```

### Database Backup

```bash
pg_dump -h localhost -U tinman tinman > backup.sql
```

## Troubleshooting

### Common Issues

**Service won't start:**
```bash
# Check database connection
alembic current

# Verify environment
env | grep TINMAN
```

**High latency:**
```bash
# Check metrics
curl http://localhost:9090/metrics | grep latency
```

**Budget exceeded:**
```python
# Reset budget period
tracker.reset_period()
```

**Approval queue growing:**
```bash
# Check pending approvals
curl http://localhost:8000/approvals/pending
```

## Support

- GitHub Issues: https://github.com/tinman/tinman/issues
- Documentation: https://tinman.dev/docs

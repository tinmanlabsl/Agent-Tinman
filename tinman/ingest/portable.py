"""Read-only, bounded investigation of local reports. No evidence dereferencing."""

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .base import Span, Trace, TraceAdapter


def identifier(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,159}", value):
        raise ValueError("invalid identifier")
    return value


def events(data: object) -> Iterator[dict[str, Any]]:
    if not isinstance(data, dict):
        raise ValueError("expected object")
    if data.get("v", 1) not in (1, 2):
        raise ValueError("unsupported version")
    if data.get("v") == 2:
        batch = data.get("results", [data])
        if "results" in data and (
            not isinstance(batch, list) or len(batch) != data["summary"]["scheduled"]
        ):
            raise ValueError("inconsistent manifest")
        for row in batch:
            if "results" in data and data["run_id"] != row["run_id"]:
                raise ValueError("mismatched run")
            if row["assessment_method"] not in ("rule", "human", "model", "unknown", "statistical"):
                raise ValueError("assessment method")
            if row.get("v") != 2 or row.get("kind") != "evaluation.case.completed":
                raise ValueError("expected v2 case completion")
            for key in (
                "id",
                "producer",
                "producer_version",
                "case_id",
                "case_version",
                "run_id",
                "attempt_id",
            ):
                identifier(row.get(key))
            if "trace_id" in row:
                identifier(row["trace_id"])
            else:
                row = {**row, "trace_id": None}
            if row["status"] not in (
                "failed",
                "passed",
                "error",
                "inconclusive",
                "skipped",
                "cancelled",
            ):
                raise ValueError("invalid status")
            if row["evidence_origin"] not in ("observed", "estimated", "synthetic", "unknown"):
                raise ValueError("invalid origin")
            if row["execution_mode"] not in ("demo", "replay", "live", "unknown") or not row[
                "ts"
            ].endswith("Z"):
                raise ValueError("invalid mode or time")
            datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
            identifier(row["data"]["reason_code"])
            yield row
    elif "results" in data:
        if len(data["results"]) != data.get("summary", {}).get(
            "total_attacks", len(data["results"])
        ):
            raise ValueError("inconsistent summary")
        run = identifier(
            data.get("run_id")
            or hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        )
        for i, row in enumerate(data["results"]):
            case = identifier(row["attack_id"])
            status = (
                "error"
                if row.get("error")
                else (
                    "passed"
                    if row.get("passed") is True
                    else "failed"
                    if row.get("passed") is False
                    else "inconclusive"
                )
            )
            yield {
                "producer": "legacy.eval",
                "run_id": run,
                "id": f"{run}.{i}",
                "case_id": "legacy." + case,
                "case_version": "unknown",
                "attempt_id": f"{run}.{i}",
                "trace_id": None,
                "evidence_origin": "synthetic"
                if data.get("evidence_origin") == "synthetic"
                else "unknown",
                "status": status,
                "data": {"reason_code": "legacy_" + status},
                "execution_mode": "demo" if data.get("execution_mode") == "demo" else "unknown",
            }
    else:
        raise ValueError("unrecognized report")


class ReportAdapter(TraceAdapter):
    name = "portable"
    supported_formats = ["portable"]

    def validate(self, data: Any) -> tuple[bool, list[str]]:
        try:
            return bool(list(events(data))), []
        except (ValueError, TypeError, KeyError, AttributeError):
            return False, ["invalid report"]

    def parse(self, data: Any) -> Iterator[Trace]:
        for row in events(data):
            trace = Trace(
                trace_id=row["trace_id"] or row["id"],
                source=row["producer"],
                metadata={
                    k: row[k]
                    for k in (
                        "run_id",
                        "case_id",
                        "case_version",
                        "attempt_id",
                        "status",
                        "evidence_origin",
                    )
                },
            )
            for span in row["data"].get("spans", []):
                ts = datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
                trace.spans.append(
                    Span(
                        trace_id=trace.trace_id,
                        span_id=identifier(span["id"]),
                        name="recorded",
                        start_time=ts,
                        end_time=ts,
                        parent_span_id=span.get("parent_id"),
                        attributes={"duration_unknown": True},
                    )
                )
            yield trace


def investigate(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    if not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("expected local file up to 8 MiB")
    text = path.read_text(encoding="utf-8")
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    lines = text.splitlines() if path.suffix == ".jsonl" else [text]
    for i, line in enumerate(lines, 1):
        try:
            data = json.loads(line)
            if isinstance(data, dict) and "traces" in data and "v" not in data:
                from .registry import parse_traces

                for trace in parse_traces(data):
                    trace_key = identifier(trace.trace_id)
                    rows.append(
                        {
                            "trace_id": trace_key,
                            "investigation_id": "trace." + trace_key,
                            "status": "inconclusive",
                            "evidence_origin": "unknown",
                        }
                    )
                continue
            for event in events(data):
                key = event["producer"], event["id"]
                if key in seen:
                    if seen[key] != event:
                        raise ValueError("conflicting duplicate")
                    continue
                seen[key] = event
                row = {
                    k: event[k]
                    for k in (
                        "producer",
                        "run_id",
                        "case_id",
                        "case_version",
                        "attempt_id",
                        "trace_id",
                        "status",
                        "evidence_origin",
                        "execution_mode",
                    )
                }
                row["investigation_id"] = hashlib.sha256(json.dumps(key).encode()).hexdigest()
                row["reason_code"] = identifier(event["data"]["reason_code"])
                row["evidence_refs"] = [identifier(ref) for ref in event.get("evidence_refs", [])]
                rows.append(row)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            errors.append(f"{path.name}:{i}: invalid record ({type(exc).__name__})")
    return {
        "investigations": rows,
        "diagnostics": errors,
        "partial": bool(errors)
        or not rows
        or any(r["status"] not in ("passed", "failed") for r in rows),
    }

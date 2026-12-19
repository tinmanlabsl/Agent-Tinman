import json
from pathlib import Path

from tinman.ingest.registry import parse_traces


def test_contract():
    event = json.loads(Path("tests/contracts/handoff.json").read_text())
    trace = parse_traces(event)[0]
    assert trace.trace_id == event["trace_id"]
    assert trace.metadata["attempt_id"] == event["attempt_id"]
    assert [s.span_id for s in trace.spans] == ["support", "calendar"]


def test_lines(tmp_path):
    from tinman.ingest.portable import investigate

    file = tmp_path / "audit.jsonl"
    row = json.loads(Path("tests/contracts/handoff.json").read_text())
    row["data"]["secret"] = "SENTINEL"
    file.write_text((json.dumps(row) + "\n") * 2 + "{")
    result = investigate(file)
    assert len(result["investigations"]) == 1 and result["partial"]
    assert "audit.jsonl:3" in result["diagnostics"][0]
    assert "SENTINEL" not in str(result)


def test_legacy(tmp_path):
    from tinman.ingest.portable import investigate

    file = tmp_path / "legacy.json"
    file.write_text(
        json.dumps({"results": [{"attack_id": "demo", "passed": True, "error": "private"}]})
    )
    result = investigate(file)["investigations"][0]
    assert result["status"] == "error" and result["evidence_origin"] == "unknown"


def test_sink(tmp_path):
    from tinman.core.event_bus import EventBus, Topics
    from tinman.ingest.sink import AttemptSink

    bus = EventBus()
    sink = AttemptSink(bus, tmp_path / "events")
    bus.publish(
        Topics.EXPERIMENT_RUN_COMPLETED,
        {"id": "a", "status": "failed", "evidence_origin": "synthetic", "secret": "SENTINEL"},
        correlation_id="run",
    )
    assert not sink.close()["degraded"]
    assert "SENTINEL" not in (tmp_path / "events").read_text()


async def test_review_and_manual_promotion(tmp_path):
    import pytest

    from tinman.demo.review import review

    source = Path("tests/contracts/recording.json")
    doc = json.loads(source.read_text())
    row = doc["results"][0]
    attempt = row["attempt_id"]
    chain = await review(source, attempt)
    assert chain[0] == row
    assert [r["data"]["verified"] for r in chain[-2:]] == [False, True]
    for event in chain:
        for field in ("case_id", "run_id", "attempt_id", "trace_id", "evidence_refs"):
            assert event[field] == row[field]
    (case,) = await review(source, attempt, pack_version="regression.v1")
    assert case["expected_claim"] is False and "attempt_id" not in case
    row["data"]["present"] = True
    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        await review(invalid, attempt)


def test_sink_write_failure_is_visible(tmp_path):
    from tinman.core.event_bus import EventBus, Topics
    from tinman.ingest.sink import AttemptSink

    bus = EventBus()
    sink = AttemptSink(bus, tmp_path)
    bus.publish(
        Topics.EXPERIMENT_RUN_COMPLETED,
        {"id": "a", "status": "failed", "evidence_origin": "synthetic", "secret": "SENTINEL"},
        correlation_id="run",
    )
    assert sink.close() == {"degraded": True, "dropped": 1}
    assert not list(tmp_path.iterdir())


async def test_review_rejects_unknown_evidence_fields(tmp_path):
    import pytest
    from tinman.demo.review import review

    doc = json.loads(Path("tests/contracts/recording.json").read_text())
    row = doc["results"][0]
    row["data"]["secret"] = "SENTINEL"
    path = tmp_path / "unknown.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="Unsupported"):
        await review(path, row["attempt_id"])

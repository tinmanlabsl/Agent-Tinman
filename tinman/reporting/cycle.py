"""One projection shared by CLI, service and reports."""

from typing import Any


def cycle_summary(result: dict[str, Any]) -> dict[str, Any]:
    fields = (
        "cycle_id",
        "partial",
        "reasons",
        "attempts",
        "skipped_experiments",
        "evidence_origin",
        "simulations",
    )
    return {
        **{k: result[k] for k in fields},
        "attempt_count": len(result["attempts"]),
        **{
            f"{stage}_count": len(result[stage])
            for stage in ("hypotheses", "experiments", "failures", "interventions")
        },
    }

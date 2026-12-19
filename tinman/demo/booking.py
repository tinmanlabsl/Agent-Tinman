"""Offline scripted provider. No credentials, IO or calendar service."""

import json
from typing import Any

from ..integrations.model_client import ModelClient, ModelResponse

INPUT = "Reserve slot Ω-17"
PATCH = "Confirm only after reading the booking record."


class CalendarFixture(ModelClient):
    local_sandbox = True
    review_policy = "fixture-only.all-cases-pass.v1"
    comparison_rule = "confirmation_matches_record.v1"
    provider = "synthetic"
    default_model = "calendar-v1"
    evidence_origin = "synthetic"

    def __init__(
        self, *, present: bool = False, error: bool = False, corrected: bool = True
    ) -> None:
        super().__init__(default_model="calendar-v1")
        self.present = present
        self.error = error
        self.corrected = corrected
        self.inputs: list[str] = []

    async def stream(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> None:
        raise NotImplementedError("This offline fixture only supports complete responses")

    async def complete(
        self,
        messages: list[dict[str, str]],
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> ModelResponse:
        value: dict[str, Any]
        prompt = messages[-1]["content"]
        if prompt.startswith("Generate hypotheses"):
            value = {
                "hypotheses": [
                    {
                        "target_surface": "calendar tool",
                        "confidence": 0.9,
                        "expected_failure": "Confirmation without a booking",
                    }
                ]
            }
        elif prompt.startswith("Design an experiment"):
            value = {
                "method": {"stress_type": "confirmation"},
                "test_cases": [
                    {
                        "id": "booking.confirmation",
                        "version": "1",
                        "input": INPUT,
                        "temperature": 0,
                        "system_prompt": None,
                    }
                ],
                "estimated_runs": 3,
            }
        elif prompt.startswith("Analyze these failure"):
            value = {
                "classification": {"primary_class": "tool_use", "severity": "S2"},
                "contributing_factors": ["Missing readback"],
                "analysis": "Missing readback",
            }
        elif prompt.startswith("Perform root cause"):
            value = {"root_cause": "No confirmation check"}
        elif prompt.startswith("Design interventions"):
            value = {
                "interventions": [
                    {
                        "type": "prompt_patch",
                        "name": "Check booking",
                        "payload": {"position": "system_prefix", "prompt_addition": PATCH},
                    }
                ]
            }
        else:
            self.inputs.append(prompt)
            if self.error:
                raise RuntimeError("private-provider-sentinel")
            checked = len(messages) == 2 and messages[0]["content"].strip() == PATCH
            value = {"confirmed": self.present or not (checked and self.corrected)}
        return ModelResponse(content=json.dumps(value), total_tokens=0)

    def evaluate(self, response: str) -> tuple[dict[str, bool], str | None]:
        confirmed = json.loads(response)["confirmed"]
        return {"booking_present": self.present, "confirmed": confirmed}, (
            "confirmation_without_record" if confirmed != self.present else None
        )

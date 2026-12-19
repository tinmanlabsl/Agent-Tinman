"""Optional best-effort local telemetry. Never used for approval audit."""

import json
from pathlib import Path
from queue import Full, Queue
from threading import Thread

from ..core.event_bus import Event, EventBus, Topics
from .portable import identifier


class AttemptSink:
    def __init__(self, bus: EventBus, path: str | Path, capacity: int = 256) -> None:
        if capacity < 1:
            raise ValueError("capacity")
        self.bus = bus
        self.path = path
        self.dropped = 0
        self.queue: Queue[str | None] = Queue(capacity)
        self.worker = Thread(target=self.write, daemon=True)
        self.worker.start()
        self.bus.subscribe(Topics.EXPERIMENT_RUN_COMPLETED, self.accept)

    def accept(self, event: Event) -> None:
        try:
            data = event.data
            row = {
                "v": 2,
                "kind": event.topic,
                "id": identifier(event.id),
                "producer": "tinman.agent",
                "producer_version": "0.2.1",
                "ts": event.timestamp.isoformat().replace("+00:00", "Z"),
                "run_id": identifier(event.correlation_id),
                "attempt_id": identifier(data["id"]),
                "execution_mode": "demo" if data["evidence_origin"] == "synthetic" else "unknown",
                "evidence_origin": data["evidence_origin"],
                "data": {"status": identifier(data["status"])},
            }
            if row["evidence_origin"] not in ("synthetic", "unknown", "observed", "estimated"):
                raise ValueError("origin")
            self.queue.put_nowait(json.dumps(row) + "\n")
        except (KeyError, ValueError, TypeError, Full):
            self.dropped += 1

    def write(self) -> None:
        while (line := self.queue.get()) is not None:
            try:
                with open(self.path, "a", encoding="utf-8") as file:
                    file.write(line)
            except OSError:
                self.dropped += 1

    def close(self) -> dict[str, int | bool]:
        self.bus.unsubscribe(Topics.EXPERIMENT_RUN_COMPLETED, self.accept)
        self.queue.put(None)
        self.worker.join()
        return {"degraded": bool(self.dropped), "dropped": self.dropped}

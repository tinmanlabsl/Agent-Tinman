"""One event loop, one configured operator, durable decision receipts."""

import asyncio
from typing import TYPE_CHECKING

from ..core.approval_handler import ApprovalContext

if TYPE_CHECKING:
    from ..tinman import Tinman
import hashlib
import hmac
import json
import os
import sqlite3
from datetime import timedelta
from uuid import uuid4

from fastapi import Header, HTTPException

from ..utils import utc_now


def operator(authorization: str = Header("")) -> str:
    token = os.environ.get("TINMAN_APPROVAL_TOKEN")
    if not token:
        raise HTTPException(503, "Operator credentials unavailable")
    if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Operator credentials required")
    return os.environ.get("TINMAN_OPERATOR", "local-operator")


class Decisions:
    def __init__(self, engine: "Tinman") -> None:
        self.engine = engine
        self.pending: dict[str, tuple[ApprovalContext, asyncio.Future[bool], tuple[str, str]]] = {}
        self.db = None
        path = os.environ.get("TINMAN_APPROVAL_AUDIT")
        if path and path != ":memory:" and os.environ.get("TINMAN_APPROVAL_TOKEN"):
            self.db = sqlite3.connect(path)
            self.db.execute("""CREATE TABLE IF NOT EXISTS decisions (
                id TEXT PRIMARY KEY, actor TEXT, decision TEXT, receipt TEXT UNIQUE,
                digest TEXT, policy TEXT, expires TEXT, decided TEXT, reason_digest TEXT)""")

    def binding(self, ctx: ApprovalContext) -> tuple[str, str]:
        policy = "v1." + self.engine.state.mode.value
        data = [
            policy,
            ctx.action_type.value,
            ctx.action_description,
            ctx.action_details,
            ctx.affected_systems,
            ctx.requester_session,
            ctx.risk_tier.value,
        ]
        return policy, hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    async def wait(self, ctx: ApprovalContext) -> bool:
        if self.db is None:
            return False
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self.pending[ctx.id] = (ctx, future, self.binding(ctx))
        try:
            return await future
        finally:
            self.pending.pop(ctx.id, None)

    def decide(self, key: str, actor: str, decision: str, reason: str | None) -> str:
        if self.db is None:
            raise HTTPException(503, "Audit unavailable")
        reason_digest = hashlib.sha256((reason or "").encode()).hexdigest()
        with self.db:
            row = self.db.execute(
                "SELECT actor,decision,reason_digest,receipt FROM decisions WHERE id=?", (key,)
            ).fetchone()
            if row:
                if row[:3] != (actor, decision, reason_digest):
                    raise HTTPException(409, "Conflicting decision")
                return str(row[3])
            if key not in self.pending:
                raise HTTPException(404, "No active request")
            ctx, future, binding = self.pending[key]
            expires = ctx.created_at + timedelta(seconds=ctx.timeout_seconds)
            if future.done() or expires <= utc_now() or binding != self.binding(ctx):
                raise HTTPException(409, "Stale approval")
            policy, digest = binding
            receipt = str(uuid4())
            self.db.execute(
                "INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    key,
                    actor,
                    decision,
                    receipt,
                    digest,
                    policy,
                    expires.isoformat(),
                    utc_now().isoformat(),
                    reason_digest,
                ),
            )
        ctx.decided_by = actor
        ctx.decision_reason = reason_digest
        future.set_result(decision == "approved")
        return receipt

    def close(self) -> None:
        for _, future, _ in self.pending.values():
            if not future.done():
                future.set_result(False)
        if self.db:
            self.db.close()
            self.db = None

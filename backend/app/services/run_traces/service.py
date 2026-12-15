"""Per-call service milestones. Losing a timing must not change a business outcome."""

import hashlib
import secrets
import time
from datetime import UTC

import anyio
from sqlalchemy import JSON, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from app.config import settings
from app.db import database
from app.models.tables import ManagedServiceCall
from app.runtime.database import RuntimeErrorCode
from app.services import managed_admission
from app.services.e2ag import verify_audit_chain
from app.services.service_runs.identity import Turn
from app.services.service_tool_gateway.audit import ServiceToolEvent

from . import Timeline, milliseconds


class ServiceTiming(database.Base):
    __tablename__ = "service_run_timings"
    call_id: Mapped[str] = mapped_column(primary_key=True)
    scope: Mapped[str]
    started_at: Mapped[float]
    offsets: Mapped[dict] = mapped_column(JSON)
    model_id: Mapped[str | None]
    upstream_span: Mapped[str]


class Recorder:
    def __init__(self, call_id, started, epoch):
        self.started = started
        self.call_id = call_id
        self.epoch = epoch
        self.span = secrets.token_hex(8)
        while self.span == "0" * 16:
            self.span = secrets.token_hex(8)
        self.offsets = {}
        self.model = None
        self.mark("admitted")

    def mark(self, event):
        self.offsets.setdefault(event, milliseconds(time.monotonic() - self.started))

    @property
    def traceparent(self):
        # CallOwner creates this UUID inside DiOS. Never propagate caller headers.
        return f"00-{self.call_id}-{self.span}-01"

    async def persist(self):
        self.mark("closed")
        try:
            with anyio.move_on_after(1, shield=True):
                async with database.async_session() as db:
                    await managed_admission.assert_not_restoring(db)
                    db.add(
                        ServiceTiming(
                            call_id=self.call_id,
                            scope=settings.runtime_scope,
                            started_at=self.epoch,
                            offsets=self.offsets,
                            model_id=self.model,
                            upstream_span=self.span,
                        )
                    )
                    await db.commit()
        except (SQLAlchemyError, RuntimeErrorCode, OSError):
            # Missing observations remain explicit in the read model.
            return


def epoch(value):
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()


def calls():
    return (
        select(Turn, ManagedServiceCall)
        .join(ManagedServiceCall, ManagedServiceCall.id == Turn.call_id)
        .where(
            Turn.scope == settings.runtime_scope,
            ManagedServiceCall.scope == settings.runtime_scope,
            ManagedServiceCall.agent_id == Turn.agent_id,
        )
    )


def tool_span(tree, record, parent, is_operator):
    if (
        not record.chain
        or not verify_audit_chain(record.chain)
        or any(
            e["trace_id"] != record.call_id or e["evidence"].get("event") != record.id
            for e in record.chain
        )
    ):
        tree.missing["mcp"] = "INVALID_AUDIT"
        return
    start = next(
        (
            e["evidence"]["at"]
            for e in record.chain
            if e["stage"] == "dispatch"
            and e["evidence"].get("reason") == "DISPATCH_RESERVED"
        ),
        None,
    )
    if start is None:
        return
    last = record.chain[-1]
    end = last["evidence"]["at"] if last["stage"] == "receipt" else None
    tree.interval(
        "mcp",
        start,
        end,
        "gateway_ledger",
        record.outcome,
        parent=parent,
        tool=record.tool if is_operator else None,
        invocation=record.id if is_operator else None,
    )
    if end is None:
        tree.missing["mcp"] = "NO_RECEIPT"


async def trace(db, turn, call, *, operator=False):
    row = await db.scalar(
        select(ServiceTiming).where(
            ServiceTiming.call_id == turn.call_id, ServiceTiming.scope == turn.scope
        )
    )
    offsets = row.offsets if row else {}
    start = row.started_at if row else epoch(call.created_at)
    tree = Timeline(
        "service",
        turn.run_id,
        turn.outcome or call.state,
        start,
        offsets.get("closed"),
        call_id=turn.call_id,
        thread_id=turn.thread_id,
        agent_id=turn.agent_id,
        app_id=turn.app_id,
        trace_id=turn.call_id if row else None,
        instance=hashlib.sha256(turn.instance.encode()).hexdigest()[:16]
        if turn.instance
        else None,
        model_id=row.model_id if row and operator else None,
        upstream_span_id=row.upstream_span if row and "sent" in offsets else None,
    )
    if call.error in {
        "SERVICE_ERROR",
        "SERVICE_CANCELLED",
        "SERVICE_DEADLINE",
        "SERVICE_IDLE_TIMEOUT",
        "SERVICE_STREAM_INCOMPLETE",
        "SERVICE_STREAM_INVALID",
        "SERVICE_ACCESS_REVOKED",
        "SERVICE_STOP_REQUESTED",
        "SERVICE_STREAM_INTERRUPTED",
    }:
        tree.data["reason"] = call.error
    if not row:
        tree.missing["run"] = (
            "IN_PROGRESS" if call.state == "active" else "NOT_RECORDED"
        )

    def phase(name, begin, end, parent="0"):
        left = offsets.get(begin) if begin else 0
        right = offsets.get(end)
        if left is None or right is None or right < left:
            tree.missing[name] = "NOT_OBSERVED"
            return None
        return tree.add(
            name, left, round(right - left, 3), "gateway_monotonic", parent=parent
        )

    phase("gateway", None, "admitted")
    phase("instance_wait", "waiting", "acquired")
    phase("instance_ready", "acquired", "ready")
    phase("dispatch", "ready", "sent")
    parent = phase("upstream", "sent", "stream_end") or "0"
    phase("first_event", "sent", "event", parent)
    phase("first_text", "sent", "text", parent)
    phase("user_first_text", None, "text")
    records = (
        await db.scalars(
            select(ServiceToolEvent)
            .where(
                ServiceToolEvent.scope == turn.scope,
                ServiceToolEvent.call_id == turn.call_id,
                ServiceToolEvent.agent_id == turn.agent_id,
                ServiceToolEvent.run_id == turn.run_id,
            )
            .order_by(ServiceToolEvent.id)
            .limit(101)
        )
    ).all()
    tree.data["truncated"] = len(records) > 100
    for event in records[:100]:
        tool_span(tree, event, parent, operator)
    return tree.result()

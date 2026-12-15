"""Persist a dispatch fence before sending. No tool bodies or access tokens."""

import time
from uuid import uuid4

from sqlalchemy import JSON
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from app.config import settings
from app.db import database
from app.runtime.database import RuntimeErrorCode
from app.runtime.store import digest
from app.services.e2ag import append_audit_entry


class ServiceToolEvent(database.Base):
    __tablename__ = "service_tool_events"
    id: Mapped[str] = mapped_column(primary_key=True)
    scope: Mapped[str]
    call_id: Mapped[str] = mapped_column(index=True)
    run_id: Mapped[str]
    agent_id: Mapped[str]
    audience: Mapped[str]
    tool: Mapped[str]
    request_digest: Mapped[str]
    write_claim: Mapped[str | None] = mapped_column(unique=True)
    outcome: Mapped[str]
    chain: Mapped[list] = mapped_column(JSON)

    @classmethod
    def start(cls, grant, tool, args, audience=""):
        return cls(
            id=uuid4().hex,
            scope=settings.runtime_scope,
            call_id=grant.call_id,
            run_id=grant.run_id,
            agent_id=grant.agent_id,
            audience=audience,
            tool=tool,
            request_digest=digest([tool, args]),
            chain=[],
        )

    async def record(self, stage, outcome, reason, *, claim=False, **details):
        if claim:
            self.write_claim = digest([self.scope, self.call_id, self.request_digest])
        self.outcome = outcome
        self.chain = append_audit_entry(
            self.chain,
            trace_id=self.call_id,
            stage=stage,
            outcome=outcome,
            evidence=dict(
                at=time.time(),
                event=self.id,
                tool=self.tool,
                audience=self.audience,
                request_digest=self.request_digest,
                reason=reason,
                **details,
            ),
        )
        async with database.async_session() as db:
            db.add(self)
            try:
                await db.commit()
            except IntegrityError:
                if not claim:
                    raise
                raise RuntimeErrorCode("WRITE_ALREADY_CLAIMED") from None

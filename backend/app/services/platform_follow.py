"""Single process rendezvous. Durable operation keys survive restarts."""

import asyncio
import re
import secrets
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from sqlalchemy import JSON, String
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from app.db import database
from app.runtime.store import digest
from app.services.platform_access import deny

DEADLINE = 20
CALL = re.compile("[A-Za-z0-9_-]{16,96}")


class Operation(database.Base):
    __tablename__ = "platform_configure_operations"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict | None] = mapped_column(JSON)


@dataclass
class Pending:
    target: str
    body: dict
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    nonce: str | None = None
    accepted: bool = False
    connected: bool = True

    def check(self):
        if not self.connected or not self.accepted:
            deny("FOLLOW_CANCELLED")


pending: dict[str, Pending] = {}


def key(user, call):
    if not CALL.fullmatch(call):
        deny("INVALID_PAGE_CALL")
    return digest([user.snapshot[1], call])


@asynccontextmanager
async def claim(user, call, target):
    operation = key(user, call)
    item = pending.get(operation)
    if item is None or target != item.target or item.nonce is not None:
        yield None
        return
    item.nonce = secrets.token_urlsafe(32)
    try:
        yield {"nonce": item.nonce, **item.body}
    finally:
        item.connected = False
        item.ready.set()


def confirm(user, call, target, nonce, body):
    item = pending.get(key(user, call))
    if (
        not item
        or item.target != target
        or not item.connected
        or item.ready.is_set()
        or not item.nonce
        or not secrets.compare_digest(item.nonce, nonce)
    ):
        deny("FOLLOW_NOT_PENDING")
    item.accepted = body == item.body
    item.ready.set()
    if not item.accepted:
        deny("FOLLOW_CANCELLED")


async def configure(user, call, target, body, apply, current):
    operation = key(user, call)
    payload = digest([user.snapshot[3], target, body.model_dump()])
    async with database.async_session() as db:
        row = await db.get(Operation, operation)
        if row:
            if row.request_hash != payload or not row.result:
                deny("FOLLOW_ALREADY_REQUESTED")
            return row.result
        if (
            body.expected_version != current["version"]
            or body.profile_digest != current["profile_digest"]
        ):
            deny("VERSION_CONFLICT")
        db.add(Operation(key=operation, request_hash=payload))
        try:
            await db.commit()
        except IntegrityError:
            deny("FOLLOW_ALREADY_REQUESTED")
    item = Pending(target, body.model_dump())
    pending[operation] = item
    try:
        async with asyncio.timeout(DEADLINE):
            await item.ready.wait()
            item.check()
            async with database.async_session() as db:
                record = await db.get(Operation, operation)

                def receipt(result):
                    item.check()
                    if user.request.scope.get("platform_disconnected"):
                        deny("FOLLOW_CANCELLED")
                    record.result = result

                user.console.configuration_receipt = receipt
                return await apply(target, body, user.request, user.console, db)
    except TimeoutError:
        deny("FOLLOW_TIMEOUT")
    finally:
        pending.pop(operation, None)

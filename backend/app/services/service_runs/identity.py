"""Application authentication, signed per-turn delegation and opaque tool grants."""

import asyncio
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import HTTPException, Request
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import ECKey
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import JSON, UniqueConstraint, select
from sqlalchemy.orm import Mapped, mapped_column

from app.config import settings
from app.db import database
from app.runtime.database import RuntimeErrorCode
from app.services import managed_admission, managed_runtime, service_profiles

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_:@.-]{1,128}$")]


class Application(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    token_sha256: str = Field(pattern="^[0-9a-f]{64}$")
    issuer: str = Field(min_length=1, max_length=256)
    audience: Identifier
    public_key: str
    agents: dict[Identifier, dict[Identifier, dict[Identifier, Identifier]]]


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    applications: dict[Identifier, Application]
    total_seconds: int = Field(default=300, ge=1, le=900)
    idle_seconds: int = Field(default=100, ge=1, le=900)


class Follow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    audience: str = Field(pattern="^(non1|dios)$")
    page_call: str = Field(pattern="^[a-zA-Z0-9_-]{16,96}$")


class FollowIntent(database.Base):
    __tablename__ = "service_follow_intents"
    call_id: Mapped[str] = mapped_column(primary_key=True)
    audience: Mapped[str]
    page_call: Mapped[str] = mapped_column(unique=True)
    dispatch_id: Mapped[str | None]


class Claims(BaseModel):
    model_config = ConfigDict(strict=True)
    app_id: Identifier
    iss: str
    sub: Identifier
    agent_id: Identifier
    aud: str
    thread_id: Identifier
    run_id: Identifier
    iat: int
    nbf: int | None = None
    exp: int
    jti: Identifier
    action: str = "run"
    follow: Follow | None = None


class Thread(database.Base):
    __tablename__ = "service_run_threads"
    scope: Mapped[str] = mapped_column(primary_key=True)
    app_id: Mapped[str] = mapped_column(primary_key=True)
    agent_id: Mapped[str] = mapped_column(primary_key=True)
    thread_id: Mapped[str] = mapped_column(primary_key=True)
    iss: Mapped[str]
    sub: Mapped[str]


class Nonce(database.Base):
    __tablename__ = "service_run_nonces"
    iss: Mapped[str] = mapped_column(primary_key=True)
    jti: Mapped[str] = mapped_column(primary_key=True)
    exp: Mapped[int]
    call_id: Mapped[str]
    action: Mapped[str]
    consumed_at: Mapped[int]


class Turn(database.Base):
    __tablename__ = "service_runs"
    __table_args__ = (UniqueConstraint("scope", "agent_id", "run_id"),)
    call_id: Mapped[str] = mapped_column(primary_key=True)
    scope: Mapped[str]
    app_id: Mapped[str]
    iss: Mapped[str]
    sub: Mapped[str]
    agent_id: Mapped[str]
    thread_id: Mapped[str]
    run_id: Mapped[str]
    exp: Mapped[int]
    policy_hash: Mapped[str]
    token_hash: Mapped[str] = mapped_column(unique=True)
    grants: Mapped[dict] = mapped_column(JSON)
    instance: Mapped[str] = mapped_column(default="")
    stop_requested: Mapped[bool] = mapped_column(default=False)
    outcome: Mapped[str] = mapped_column(default="")
    receipt_hash: Mapped[str] = mapped_column(default="")


@dataclass(frozen=True)
class Grant:
    app_id: str
    iss: str
    sub: str
    agent_id: str
    thread_id: str
    run_id: str
    call_id: str
    audience: str
    grant_ref: str
    exp: int
    tools: tuple[str, ...] = ()


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def policy() -> Policy:
    try:
        return Policy.model_validate_json(
            Path(os.environ["DIOS_SERVICE_POLICY_FILE"]).read_bytes()
        )
    except (KeyError, OSError, ValueError):
        raise HTTPException(503, "SERVICE_POLICY_UNAVAILABLE") from None


def authenticate(
    request: Request, agent_id: str, thread_id: str, run_id: str, action: str
):
    config = policy()
    invalid = HTTPException(401, "INVALID_SERVICE_IDENTITY")
    try:
        (auth,) = request.headers.getlist("authorization")
        (assertion,) = request.headers.getlist("x-user-assertion")
        scheme, token = auth.split(" ")
        if (
            scheme.lower() != "bearer"
            or not token
            or not token.isascii()
            or len(assertion) > 8192
        ):
            raise invalid
        fingerprint = digest(token)
        ((app_id, app),) = [
            item
            for item in config.applications.items()
            if hmac.compare_digest(item[1].token_sha256, fingerprint)
        ]
        key = ECKey.import_key(app.public_key)
        if key.is_private or key.curve_name != "P-256":
            raise invalid
        verified = jwt.decode(assertion, key, algorithms=["ES256"])
        claims = Claims.model_validate(verified.claims)
    except (ValueError, TypeError, KeyError, JoseError, RecursionError):
        raise invalid from None
    now = time.time()
    if (
        claims.app_id != app_id
        or claims.iss != app.issuer
        or claims.aud != app.audience
        or claims.agent_id != agent_id
        or claims.thread_id != thread_id
        or claims.run_id != run_id
        or claims.action != action
        or not claims.iat <= now < claims.exp
        or (claims.nbf is not None and claims.nbf > now)
        or claims.exp - claims.iat > config.total_seconds
    ):
        raise invalid
    if claims.sub not in app.agents.get(agent_id, {}):
        raise HTTPException(403, "SERVICE_ACCESS_DENIED")
    return config, app, claims


def profile_for(agent_id):
    profile = service_profiles.read_profile(agent_id)
    if profile is None:
        raise RuntimeErrorCode("SERVICE_PROFILE_REQUIRED")
    return profile


def fingerprint(app: Application, target: Claims | Turn, profile=None) -> str:
    # Revocation of one subject must not interrupt other users.
    return digest(
        json.dumps(
            [
                (profile or profile_for(target.agent_id)).digest,
                app.model_dump(exclude={"agents"}),
                app.agents.get(target.agent_id, {}).get(target.sub),
            ],
            sort_keys=True,
        )
    )


def authorized(turn: Turn, profile=None) -> bool:
    app = policy().applications.get(turn.app_id)
    return bool(
        app
        and turn.exp > time.time()
        and not turn.stop_requested
        and turn.policy_hash == fingerprint(app, turn, profile)
        and app.agents.get(turn.agent_id, {}).get(turn.sub) == turn.grants
    )


async def instance(agent_id: str) -> str:
    adapter = managed_runtime.managed_adapter()
    current = await adapter.observe(managed_runtime.handle("service", agent_id))
    if not current.alive or current.state != "running" or not current.process_instance:
        raise HTTPException(503, "SERVICE_INSTANCE_UNAVAILABLE")
    return current.process_instance


async def resolve_grant(token: str, audience: str | None = None) -> Grant:
    """Recheck immediately before each dispatch. Never accept a caller-supplied principal."""
    async with database.async_session() as db:
        turn = await db.scalar(
            select(Turn).where(
                Turn.scope == settings.runtime_scope, Turn.token_hash == digest(token)
            )
        )
        invalid = HTTPException(401, "SERVICE_GRANT_INVALID")
        if not turn:
            raise invalid
        try:
            call = await managed_admission.validate_call(
                db, turn.call_id, turn.agent_id
            )
            if (
                not call.dispatched
                or not await asyncio.to_thread(authorized, turn)
                or turn.instance != await instance(turn.agent_id)
            ):
                raise invalid
        except RuntimeErrorCode:
            raise invalid from None
        try:
            # Reject a crashed owner even before the recovery sweep settles the call.
            async with managed_runtime.exclusive("service-call:" + turn.call_id):
                raise invalid
        except RuntimeErrorCode as exc:
            if exc.code != "RUNTIME_OPERATION_IN_PROGRESS":
                raise invalid from None
        await db.refresh(turn)
        await db.refresh(call)
        try:
            profile = await asyncio.to_thread(profile_for, turn.agent_id)
        except RuntimeErrorCode:
            raise invalid from None
        if call.state != "active" or not authorized(turn, profile):
            raise invalid
        if audience is not None and audience not in turn.grants:
            raise HTTPException(403, "SERVICE_GRANT_DENIED")
        return Grant(
            turn.app_id,
            turn.iss,
            turn.sub,
            turn.agent_id,
            turn.thread_id,
            turn.run_id,
            turn.call_id,
            audience or "",
            turn.grants.get(audience, ""),
            turn.exp,
            tuple(profile.config.tools),
        )

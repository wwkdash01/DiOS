"""Only align a dormant non-front Service with its deployment-pinned profile."""

import asyncio
import os
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Text, cast, literal, select, update

from app.api.os.runtime_tasks import RuntimeRoute, service
from app.config import settings
from app.db.database import get_db
from app.models.tables import Agent, AgentRuntime, ManagedServiceCall
from app.runtime.database import RuntimeErrorCode
from app.runtime.store import digest
from app.services import (
    agent_runtime,
    managed_admission,
    managed_runtime,
    service_profiles,
)
from app.services.service_runs import identity

router = APIRouter(
    prefix="/runtime/agent-targets",
    tags=["runtime-agent-targets"],
    route_class=RuntimeRoute,
)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Grant(Strict):
    principal: dict
    caller_agent: str
    target: str
    profile_digest: str = Field(pattern="^[a-f0-9]{64}$")
    configure: bool = False


class Policy(Strict):
    version: Literal[1]
    grants: list[Grant]


class Apply(Strict):
    expected_version: str = Field(pattern="^[a-f0-9]{64}$")
    profile_digest: str = Field(pattern="^[a-f0-9]{64}$")


def allowed(principal):
    try:
        path = Path(os.environ["DIOS_AGENT_TARGETS_FILE"])
        if (
            not path.is_absolute()
            or path.resolve() != path
            or path.stat().st_size > 131072
        ):
            raise ValueError
        policy = Policy.model_validate_json(path.read_bytes())
    except (KeyError, OSError, ValueError):
        raise RuntimeErrorCode("AUTH_ACTION_DENIED") from None
    fronts = {
        name for app in identity.policy().applications.values() for name in app.agents
    }
    result = {}
    for entry in policy.grants:
        if entry.principal != principal:
            continue
        if (
            entry.caller_agent not in fronts
            or entry.target in fronts
            or entry.target == principal["id"]
            or entry.target in result
        ):
            raise RuntimeErrorCode("AUTH_ACTION_DENIED")
        result[entry.target] = entry
    return result


async def grants(s, request):
    if (
        not request.headers.get("authorization", "").lower().startswith("bearer ")
        or not s.principal
        or s.scope != settings.runtime_scope
    ):
        raise RuntimeErrorCode("AUTH_ACTION_DENIED")
    await s.credential_recheck()
    return await asyncio.to_thread(allowed, s.principal)


async def authorize(s, request, agent_id, *, write=False):
    grant = (await grants(s, request)).get(agent_id)
    if not grant or (write and not grant.configure):
        raise RuntimeErrorCode("AUTH_ACTION_DENIED")
    profile = await asyncio.to_thread(service_profiles.read_profile, agent_id)
    if not profile or profile.digest != grant.profile_digest:
        raise RuntimeErrorCode("SERVICE_PROFILE_CHANGED")
    return grant, profile


def version(agent, profile):
    return digest(
        [
            agent.id,
            agent.created_at.isoformat(),
            agent.workspace_path,
            agent.model,
            agent.skills,
            profile.digest,
        ]
    )


async def target(db, agent_id):
    agent = await db.get(Agent, agent_id)
    if (
        not agent
        or agent.mode != "service"
        or agent.role != "agent"
        or not agent.workspace_path
    ):
        raise RuntimeErrorCode("NOT_FOUND")
    if agent.env or agent.mcp_config_path or agent.mcp_server_ids:
        raise RuntimeErrorCode("SERVICE_PROFILE_MISMATCH")
    runtime = await db.get(AgentRuntime, agent_id)
    if runtime and runtime.container_id != managed_runtime.handle("service", agent_id):
        raise RuntimeErrorCode("LEGACY_RUNTIME_REQUIRES_DRAIN")
    return agent


def view(agent, grant, profile, state, healthy):
    config = profile.config
    return dict(
        agent_id=agent.id,
        version=version(agent, profile),
        can_configure=grant.configure,
        model=config.model,
        skills=config.skills,
        tools=config.tools,
        profile_digest=profile.digest,
        configured=agent.model == config.model and agent.skills == config.skills,
        runtime_state=state,
        healthy=healthy,
        applied_version_verified=False,
    )


@router.get("")
async def listing(request: Request, s=Depends(service)):
    permissions = await grants(s, request)
    return {
        "items": [
            dict(agent_id=g.target, can_configure=g.configure)
            for g in permissions.values()
        ]
    }


@router.get("/{agent_id}")
async def detail(
    agent_id: str, request: Request, s=Depends(service), db=Depends(get_db)
):
    grant, profile = await authorize(s, request, agent_id)
    agent = await target(db, agent_id)
    adapter = managed_runtime.managed_adapter()
    handle = managed_runtime.handle("service", agent_id)
    observation = await adapter.observe(handle)
    healthy = None
    if observation.alive and observation.state == "running":
        healthy = await agent_runtime._health_check(
            await adapter.endpoint(handle, 8000), retries=1, interval=0
        )
    if (grant, profile) != await authorize(s, request, agent_id):
        raise RuntimeErrorCode("AUTH_ACTION_DENIED")
    return view(agent, grant, profile, observation.state, healthy)


@router.post("/{agent_id}")
async def configure(
    agent_id: str, body: Apply, request: Request, s=Depends(service), db=Depends(get_db)
):
    grant, profile = await authorize(s, request, agent_id, write=True)
    if profile.digest != body.profile_digest:
        raise RuntimeErrorCode("SERVICE_PROFILE_CHANGED")
    handle = managed_runtime.handle("service", agent_id)
    async with managed_admission.gate(db), managed_runtime.exclusive(handle):
        agent = await target(db, agent_id)
        if version(agent, profile) != body.expected_version:
            raise RuntimeErrorCode("VERSION_CONFLICT")
        busy = await db.scalar(
            select(ManagedServiceCall.id)
            .where(
                ManagedServiceCall.scope == settings.runtime_scope,
                ManagedServiceCall.agent_id == agent_id,
                ManagedServiceCall.state.in_(("active", "unknown")),
            )
            .limit(1)
        )
        observation = await managed_runtime.managed_adapter().observe(handle)
        if (
            busy
            or observation.alive
            or observation.state not in {"absent", "exited", "dead"}
        ):
            raise RuntimeErrorCode("SERVICE_DRAIN_REQUIRED")
        if (grant, profile) != await authorize(s, request, agent_id, write=True):
            raise RuntimeErrorCode("AUTH_ACTION_DENIED")
        # Narrow compare-and-set also protects against out-of-band console edits.
        change = (
            update(Agent)
            .where(
                Agent.id == agent_id,
                Agent.created_at == agent.created_at,
                Agent.mode == "service",
                Agent.role == "agent",
                Agent.model == agent.model,
                Agent.workspace_path == agent.workspace_path,
                Agent.mcp_config_path == "",
                cast(Agent.skills, Text)
                == literal(agent.skills, type_=Agent.skills.type).cast(Text),
                cast(Agent.mcp_server_ids, Text)
                == literal([], type_=Agent.mcp_server_ids.type).cast(Text),
                cast(Agent.env, Text) == literal({}, type_=Agent.env.type).cast(Text),
            )
            .values(model=profile.config.model, skills=profile.config.skills)
            .execution_options(synchronize_session=False)
        )
        if (await db.execute(change)).rowcount != 1:
            raise RuntimeErrorCode("VERSION_CONFLICT")
        await db.refresh(agent)
        if (
            await asyncio.to_thread(
                service_profiles.checked_profile, agent, required=True
            )
        ).digest != profile.digest:
            raise RuntimeErrorCode("SERVICE_PROFILE_CHANGED")
        if (grant, profile) != await authorize(s, request, agent_id, write=True):
            raise RuntimeErrorCode("AUTH_ACTION_DENIED")
        result = view(agent, grant, profile, observation.state, None)
        if receipt := getattr(s, "configuration_receipt", None):
            receipt(result)
        await db.commit()
        return result

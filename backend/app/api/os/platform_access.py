"""Opt-in human workbench. Browser and OAuth MCP share the same dispatch."""

import asyncio
import json
import os
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.api.os import agent_targets
from app.api.os.runtime_tasks import RuntimeRoute
from app.db import database
from app.runtime.database import RuntimeErrorCode
from app.services.platform_access import (
    Identity,
    Limits,
    Strict,
    deny,
    directory,
    limits,
)

router = APIRouter(prefix="/api/os/runtime/access", route_class=RuntimeRoute)


async def browser(request: Request):
    return await Identity(request, "web").check()


web_user = Depends(browser)


class Edit(Strict):
    version: int
    permissions: Limits


@router.get("/grants")
async def grants(user=web_user):
    if not user.manage:
        deny()
    items = []
    for pid, person in user.config.people.items():
        if person.manage:
            continue
        _, version, permissions = await limits(user.config, pid)
        items.append(
            {
                "principal": pid,
                "subject": person.subject,
                "version": version,
                "maximum": person.model_dump(include={"runs", "targets"}),
                "permissions": permissions.model_dump(),
            }
        )
    return {"items": items}


@router.put("/grants/{pid}")
async def edit(pid: str, body: Edit, user=web_user):
    return await user.change(pid, body.version, body.permissions)


async def dispatch(user, name, args):
    await user.check()
    if name == "dios_get_run":
        rid = args["run_id"]
        if rid not in user.active.runs:
            deny()
        value = await user.console.detail(rid)
        await user.check()
        return {
            k: value[k]
            for k in (
                "id",
                "state",
                "version",
                "attempt_id",
                "created_at",
                "updated_at",
                "cancel_requested",
                "profile_id",
            )
        }
    if name == "dios_list_agent_targets":
        grants = await agent_targets.grants(user.console, user.request)
        return {
            "items": [
                {
                    "agent_id": t,
                    "can_configure": user.can_write and write and grants[t].configure,
                }
                for t, write in user.active.targets.items()
                if t in grants
            ]
        }
    target = args["agent_id"]
    if target not in user.active.targets:
        deny()
    write = user.can_write and user.active.targets[target]
    if name == "dios_get_agent_target":
        async with database.async_session() as db:
            data = await agent_targets.detail(target, user.request, user.console, db)
            data["can_configure"] = data["can_configure"] and write
            return data
    if name != "dios_configure_agent" or not write:
        deny()
    body = agent_targets.Apply.model_validate(
        {k: v for k, v in args.items() if k != "agent_id"}
    )
    await agent_targets.authorize(user.console, user.request, target, write=True)
    async with database.async_session() as db:
        return await agent_targets.configure(
            target, body, user.request, user.console, db
        )


@router.get("/runs")
async def runs(user=web_user):
    items = []
    for rid in user.active.runs:
        try:
            items.append(await dispatch(user, "dios_get_run", {"run_id": rid}))
        except RuntimeErrorCode as exc:
            if exc.code != "NOT_FOUND":
                raise
    return {"items": items}


@router.get("/targets")
async def targets(user=web_user):
    return await dispatch(user, "dios_list_agent_targets", {})


async def read(user, kind, object_id):
    if kind == "runs":
        return await dispatch(user, "dios_get_run", {"run_id": object_id})
    if kind == "targets":
        return await dispatch(user, "dios_get_agent_target", {"agent_id": object_id})
    deny("NOT_FOUND")


@router.get("/{kind}/{object_id}")
async def detail(kind: str, object_id: str, user=web_user):
    return await read(user, kind, object_id)


@router.post("/targets/{target}")
async def configure(target: str, body: agent_targets.Apply, user=web_user):
    return await dispatch(
        user, "dios_configure_agent", dict(agent_id=target, **body.model_dump())
    )


@router.get("/{kind}/{object_id}/events")
async def events(kind: str, object_id: str, user=web_user):
    initial = await read(user, kind, object_id)

    async def stream():
        current, previous = initial, None
        while True:
            if current != previous:
                yield "event: snapshot\ndata: " + json.dumps(current) + "\n\n"
                previous = current
            else:
                yield ": keepalive\n\n"
            await asyncio.sleep(3)
            try:
                current = await read(user, kind, object_id)
            except RuntimeErrorCode as exc:
                yield "event: denied\ndata: " + exc.code + "\n\n"
                return

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
    )


def install(app):
    if not os.environ.get("DIOS_PLATFORM_ACCESS_FILE"):
        return
    from dios_platform_mcp.oauth import Resource

    resource = Resource(directory(), Identity, dispatch, RuntimeErrorCode)
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with original(application) as state, resource.manager.run():
            yield state

    app.router.lifespan_context = lifespan
    app.router.routes.extend(resource.routes())
    app.include_router(router)

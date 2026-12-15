"""Loopback-only Console fixture with an E2AG session, a local MCP endpoint and manual scheduler ticks."""

import argparse
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import time
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]


async def bind(f, goal, session):
    from app.runtime.authorization import WorkAuthorizationContext

    store = f.console.store
    row = await f.console.submit("review", "first-item", goal, session)
    worker = "worker-" + session
    await store.register_worker(worker, "instance", "host", os.getpid())
    attempt = await store.claim(worker, "instance")
    run = await store.get(row["id"])
    binding = (row["id"], attempt["id"], worker, "instance", attempt["epoch"])
    context = WorkAuthorizationContext("one", *binding, attempt["authorization_epoch"],
                                       None, run["input"]["work_authorization_ref"])
    await f.verifier(context, "execute")
    await store.report(*binding, 1, "preparing")
    await store.report(*binding, 2, "creating_session")
    await f.verifier(replace(context, session_id=session), "execute")
    await store.report(*binding, 3, "waiting_model", session_id=session)
    return row["id"]


async def tools(f, port, tokens):
    from app.runtime.mcp_tool_transport import McpHttpTransport
    from app.runtime.store import digest
    from app.runtime.tool_catalog import FileApprovers, FileToolCatalog
    from app.runtime.tool_invocations import ToolInvocations

    registration = dict(transport="mcp-http", url=f"http://127.0.0.1:{port}/mcp", name="tool-a", approval_required=True,
                        input_schema=dict(type="object", properties={"query": {"type": "string"}},
                                          required=["query"], additionalProperties=False),
                        result_schema=dict(type="object", required=["content"]))
    grant = dict(action="sample.check", resource_kind="mcp_tool", resource_id="review/tool-a",
                 resource_version=digest(registration), constraint_revision="test-policy")
    catalog, approvers = f.root / "tools.json", f.root / "approvers.json"
    catalog.write_text(json.dumps(dict(version=1, tools={"tool-a": dict(registration, enabled=True, permission=grant)})))
    identities = {"independent": "subject:c", "owner": "operator:test", "other": "subject:other"}
    approvers.write_text(json.dumps(dict(version=1, approvers=[
        dict(enabled=True, subject=subject, scopes=["one"], tools=["tool-a"],
             token_sha256=hashlib.sha256(tokens[key].encode()).hexdigest()) for key, subject in identities.items()])))
    policy = f.policy.configuration()
    for layer in policy["profiles"]["review"]["permissions"].values():
        layer.append(grant)
    f.policy.path.write_text(json.dumps(policy))
    gate = ToolInvocations(f.console.store, f.policy, FileToolCatalog(catalog), f.console.provider,
                           McpHttpTransport(), FileApprovers(approvers))
    f.console.tools = gate
    run = await bind(f, "Review sample", "session-main")
    other = await bind(f, "Separate work", "session-other")
    for role in ("b", "c"):
        actions = ["run.read", "tool.read"]
        if role == "c":
            actions.append("tool.approve")
        f.directory["principals"][role]["objects"][run] = actions
    f.save()
    original = gate.recover_receipt

    async def strand_once(*args, **kwargs):
        gate.recover_receipt = original
        raise OSError("Simulated control write failure after receipt persisted")

    gate.recover_receipt = strand_once
    return dict(run=run, other=other)


async def subscriptions():
    from app.db.database import async_session
    from app.models.tables import Agent, Subscription
    from app.services import durable_cron as cron

    start = datetime.now(UTC).replace(second=0, microsecond=0)
    async with async_session() as db:
        db.add(Agent(id="demo", name="Demo", mode="task", workspace_path="", capabilities={
            "governance": {"allowed_event_sources": ["cron/*"], "allowed_event_types": ["cron.tick"]}}))
        await db.flush()
        for name in ("timer-retry", "timer-discard"):
            sub = Subscription(id=name, agent_id="demo", source_pattern="cron/*",
                               event_types=["cron.tick"], cron_expression="* * * * *", enabled=True)
            db.add(sub)
            await db.flush()
            await cron.synchronize(db, sub, start)
        await db.commit()
    with patch("app.services.event_dispatcher.dispatch_event", side_effect=ConnectionError):
        for minute in (1, 3, 7):
            await cron.CronScheduler()._tick(start + timedelta(minutes=minute))


async def ticks(root, f, clock):
    from app.services.run_schedules import RunSchedules

    manager = RunSchedules(f.console)
    for name in ("overdue", "change", "retry", "next"):
        while not (root / name).exists():
            await asyncio.sleep(.1)
        if name == "overdue":
            clock.return_value += 61
        else:
            if name == "change":
                policy = f.policy.configuration()
                policy["actor"] = "service:renewed"
                f.policy.path.write_text(json.dumps(policy))
            if name != "retry":
                clock.return_value = (await manager.list())["items"][0]["next_due"] + .1
            await manager.tick()
        (root / (name + ".done")).touch()


def create(root, dist, port):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.environ.update(DIOS_DATABASE_URL="sqlite+aiosqlite:///" + str(root / "console.sqlite"),
                      DIOS_WORKSPACE_ROOT=str(root / "workspace"), DIOS_RUNTIME_SCOPE="one",
                      DIOS_MANAGED_RUNTIME_LOCK_DIR=str(root / "locks"), DIOS_E2AG_MODE="enforce")
    from app.api.os import agents, events, models, subscriptions as subscription_api, run_schedules, runtime_schedules
    from app.config import settings
    from app.db.database import engine, init_db
    from app.runtime.database import Database
    from test_runtime_principals import PrincipalTests

    f = PrincipalTests()

    @asynccontextmanager
    async def lifespan(app):
        await f.asyncSetUp()
        try:
            tokens = {key: secrets.token_urlsafe(32) for key in ("operator", "owner", "independent", "other")}
            settings.access_token = tokens["operator"]
            for router in (agents, events, models, subscription_api, run_schedules, runtime_schedules):
                f.app.include_router(router.router, prefix="/api/os")
            await init_db()
            await subscriptions()
            for role, token in dict(tokens, **f.tokens).items():
                path = root / (role + ".token")
                path.write_text(token)
                path.chmod(0o600)
            clock = AsyncMock(return_value=time.time())
            with patch.object(Database, "now", clock):
                runs = await tools(f, port, tokens)
                task = asyncio.create_task(ticks(root, f, clock))
                (root / "ready").write_text(json.dumps(runs))
                try:
                    yield
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        finally:
            (root / "ready").unlink(missing_ok=True)
            for path in root.glob("*.token"):
                path.unlink()
            await engine.dispose()
            await f.asyncTearDown()

    app = FastAPI(lifespan=lifespan)

    @app.post("/mcp")
    async def endpoint(request: Request):
        body = await request.json()
        if body["method"] == "notifications/initialized":
            return Response(status_code=202)
        if body["method"] == "initialize":
            result = dict(protocolVersion="2025-06-18", capabilities={"tools": {}},
                          serverInfo={"name": "sample", "version": "1"})
        elif body["method"] == "tools/call" and body["params"]["name"] == "tool-a":
            query = body["params"]["arguments"]["query"]
            with (root / "calls").open("a") as log:
                print(json.dumps(query), file=log)
            result = {"content": [{"type": "text", "text": query + ": OK"}], "isError": False}
        else:
            return Response(status_code=400)
        return {"jsonrpc": "2.0", "id": body["id"], "result": result}

    @app.middleware("http")
    async def proxy(request: Request, call_next):
        path = request.url.path.removeprefix("/dios")
        if path == "/api/auth/status":
            return Response('{"access_token_required":true}', media_type="application/json")
        if path.startswith("/api/os/"):
            if not path.startswith("/api/os/runtime/") and request.method != "GET":
                return Response(status_code=405)
            request.scope["path"] = path
        return await call_next(request)

    app.mount("/dios", StaticFiles(directory=dist, html=True))
    app.mount("/", lambda scope, receive, send: f.app(scope, receive, send))
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--port", type=int, default=13497)
    args = parser.parse_args()
    uvicorn.run(create(args.root.resolve(), args.dist, args.port), host="127.0.0.1", port=args.port, log_level="warning")

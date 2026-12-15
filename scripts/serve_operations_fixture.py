"""Loopback Console rehearsal with disposable catalogs, real local Docker observations and a missing image."""

import argparse
from contextlib import asynccontextmanager, AsyncExitStack
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]


async def targets(f, root, running):
    from app.db.database import async_session
    from app.models.tables import Agent, Subscription
    from app.services import service_profiles

    def write(name, value):
        path = root / name
        path.write_text(json.dumps(value))
        return path

    def source(path):
        return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())

    target = "sandbox-" + secrets.token_hex(2)
    async with async_session() as db:
        db.add(Agent(id=target, name="Sandbox Service", mode="service", role="agent",
                     model="old", workspace_path=str(root / "workspace" / target)))
        db.add(Agent(id=running, name="Healthy Service", mode="service", role="agent",
                     model="demo-model", skills=["demo-skill"], workspace_path=str(root / "workspace" / running)))
        # A legacy registration with no workspace fails before a launch can be recorded.
        db.add(Agent(id="unready", name="No workspace", mode="task", workspace_path="",
                     capabilities={"governance":{"allowed_event_sources":["github/demo/unready"],
                                                 "allowed_event_types":["git.push"]}}))
        db.add(Subscription(agent_id="unready", source_pattern="github/demo/unready", event_types=["git.push"]))
        await db.commit()
    profile = write("profile.json", dict(provider="openai", model="demo-model", skills=["demo-skill"],
                                        base_url="https://model.invalid/v1", tools=["tool-a"],
                                        tool_gateway="https://gateway.invalid/v1/service-tools/mcp"))
    skill = root / "SKILL.md"
    skill.write_text("---\nname: demo-skill\ndescription: Demo\n---\nCheck a sample.\n")
    profile.chmod(0o444)
    skill.chmod(0o444)
    binding = dict(profile_id="demo-v1", config=source(profile), skills={"demo-skill": source(skill)},
                   secret=dict(ref="demo/model", version="v1"))
    os.environ["DIOS_SERVICE_PROFILES_FILE"] = str(write("services.json", dict(version=1, agents={target: binding, running: binding})))
    os.environ["DIOS_SERVICE_POLICY_FILE"] = str(write("apps.json", dict(applications={
        "sample": dict(issuer="fixture", audience="service", public_key="unused", token_sha256="0"*64,
                       agents={"front": {}})})))
    grants = [dict(principal=f.policy.identity_provider().authenticate(f.tokens[key], "one"),
                   caller_agent="front", target=target, configure=key == "a",
                   profile_digest=service_profiles.read_profile(target).digest) for key in ("a", "b")]
    grants.append(dict(grants[0], target=running, configure=False))
    os.environ["DIOS_AGENT_TARGETS_FILE"] = str(write("targets.json", dict(version=1, grants=grants)))
    return target


async def start_service(stack, root, running, image, desktop):
    from app.config import settings
    from app.db.database import async_session
    from app.models.tables import Agent
    from app.services import agent_runtime, managed_runtime, service_profiles
    from app.runtime.providers import managed_adapter

    adapter = managed_adapter()
    client = adapter.client
    if client.images.get(image).id != image:
        raise RuntimeError("Use a fixed local image ID")
    network = client.networks.create("browser-" + secrets.token_hex(8), internal=True)
    stack.callback(network.remove)
    if desktop:
        # Reuse the Service qualification's loopback-only relay on Docker Desktop.
        sys.path.insert(0, str(ROOT / "integrations/dual-mode/service"))
        from check import desktop_relay
        desktop_relay(stack, adapter, image, network.name)
    key = root / "model_key"
    key.write_text(secrets.token_hex(32))
    key.chmod(0o444)
    vault = root / "vault.json"
    vault.write_text(json.dumps(dict(version=1, secrets={"demo/model": dict(
        path=str(key), sha256=hashlib.sha256(key.read_bytes()).hexdigest(), version="v1",
        profiles=["demo-v1"], scope="one", state="active")})))
    vault.chmod(0o600)
    settings.runtime_secrets_file = str(vault)
    settings.managed_runtime_user = "10001:10001"
    settings.managed_runtime_memory_bytes = 1024**3
    settings.diagent_service_image = image
    settings.docker_network = network.name
    handle = managed_runtime.handle("service", running)
    if (await adapter.observe(handle)).state != "absent":
        raise RuntimeError("Service handle already exists")
    async with async_session() as db:
        spec = await service_profiles.launch(await db.get(Agent, running), expected_digest=service_profiles.read_profile(running).digest)
    await adapter.start(handle, spec)
    stack.push_async_callback(adapter.remove, handle)
    stack.push_async_callback(adapter.stop, handle)
    endpoint = await adapter.endpoint(handle, 8000)
    if not await agent_runtime._health_check(endpoint, retries=30, interval=.3):
        raise RuntimeError("Service did not become ready")


def create(root, dist, image, desktop):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.environ.update(DIOS_DATABASE_URL="sqlite+aiosqlite:///" + str(root / "console.sqlite"),
                      DIOS_WORKSPACE_ROOT=str(root / "workspace"), DIOS_RUNTIME_SCOPE="one",
                      DIOS_MANAGED_RUNTIME_LOCK_DIR=str(root / "locks"), DIOS_DOCKER_NETWORK="none",
                      DIOS_SHARED_CLI_ROOT=str(root / "cli"), DIOS_E2AG_MODE="enforce")
    from app.api.os import (agents, a2a, agent_targets, application_contracts, connectors, events,
                            mcp_servers, models, runtime_a2a, run_schedules, skills, subscriptions)
    from app.config import settings
    from app.db.database import engine, init_db
    from app.runtime.providers import managed_adapter
    from test_runtime_principals import PrincipalTests

    f = PrincipalTests()

    @asynccontextmanager
    async def lifespan(app):
        await f.asyncSetUp()
        try:
            settings.access_token = secrets.token_urlsafe(32)
            settings.diagent_image = "missing-" + secrets.token_hex(16)
            settings.webhook_secrets = {}
            settings.host_workspace_root = settings.host_shared_cli_root = ""
            if managed_adapter().client.api.base_url != "http+docker://localhost":
                raise RuntimeError("Local Docker required")
            for router in (agents, a2a, agent_targets, application_contracts, connectors, events,
                           mcp_servers, models, runtime_a2a, run_schedules, skills, subscriptions):
                f.app.include_router(router.router, prefix="/api/os")
            await init_db()
            running = secrets.token_hex(6)
            target = await targets(f, root, running)
            for role, token in dict(operator=settings.access_token, **f.tokens).items():
                path = root / (role + ".token")
                path.write_text(token)
                path.chmod(0o600)
            async with AsyncExitStack() as stack:
                await start_service(stack, root, running, image, desktop)
                (root / "ready").write_text(json.dumps(dict(target=target, running=running,
                                                           image=image, desktop_relay=desktop)))
                yield
        finally:
            (root / "ready").unlink(missing_ok=True)
            for path in root.glob("*.token"):
                path.unlink()
            (root / "model_key").unlink(missing_ok=True)
            await engine.dispose()
            await f.asyncTearDown()

    app = FastAPI(lifespan=lifespan)

    @app.middleware("http")
    async def proxy(request: Request, call_next):
        path = request.url.path.removeprefix("/dios")
        if path == "/api/auth/status":
            return Response('{"access_token_required":true}', media_type="application/json")
        if path.startswith("/api/os/"):
            if path.startswith("/api/os/agents") and request.method in {"POST", "PUT"}:
                body = await request.json()
                if body.get("workspace_path") and not Path(body["workspace_path"]).resolve().is_relative_to(root):
                    return Response(status_code=400)
            if path.startswith("/api/os/skills") and request.method != "GET" and path != "/api/os/skills":
                return Response(status_code=405)
            request.scope["path"] = path
            # Resolve named A2A routes against the mounted runtime application.
            request.scope["router"] = f.app.router
            if path.startswith("/api/os/events/") and path.endswith("/retry") and request.method == "POST":
                # Complete one real retry scan before the browser refreshes the log.
                result = await call_next(request)
                if result.status_code == 200:
                    from app.services.event_retry_worker import EventRetryWorker
                    await EventRetryWorker()._tick()
                return result
        return await call_next(request)

    app.mount("/dios", StaticFiles(directory=dist, html=True))
    app.mount("/", lambda scope, receive, send: f.app(scope, receive, send))
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--desktop-relay", action="store_true")
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--port", type=int, default=13496)
    args = parser.parse_args()
    uvicorn.run(create(args.root.resolve(), args.dist, args.image, args.desktop_relay), host="127.0.0.1", port=args.port, log_level="warning")

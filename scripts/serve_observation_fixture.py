"""Loopback Console for Task and Service timing with pinned local images."""

import argparse
import asyncio
import json
from contextlib import asynccontextmanager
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


async def drive(f, options):
    from app.runtime.docker_adapter import DockerRuntimeAdapter
    from app.runtime.worker import Worker, read_profile
    from serve_release_fixture import HEALTH
    from work_auth_fixtures import policy_fixture

    adapter = DockerRuntimeAdapter(secrets.token_hex(16))
    try:
        if adapter.client.api.base_url != "http+docker://localhost" or adapter.client.images.get(options.image).id != options.image:
            raise RuntimeError("Use a fixed local Docker image")
        raw = f.profile
        raw["launch"] = dict(image=options.image, command=["python", "-c", HEALTH], network="none")
        catalog = json.loads(f.input_catalog.read_text())
        catalog.update(requires_e2ag=True, result_schema={"type":"object","required":["summary"],
                       "properties":{"summary":{"type":"string"}}})
        f.input_catalog.write_text(json.dumps(catalog))
        (f.profiles / "review.json").write_text(json.dumps(raw))
        _, spec = read_profile("review", value=raw)
        source, _ = policy_fixture(f.root, "review", spec)
        policy = source.configuration()
        policy["identity_catalog"] = str(f.identities)
        f.policy.path.write_text(json.dumps(policy))
        for row in f.directory["principals"].values():
            row["profiles"]["review"]["permissions"] = policy["profiles"]["review"]["permissions"]["caller"]
        f.save()
        while True:
            request = options.root / "work"
            while not request.exists():
                await asyncio.sleep(.1)
            request.unlink()
            result = await Worker(f.console.store, adapter, "review", spec, f.console.provider,
                authorization_verifier=f.verifier, poll_interval=.05).once()
            (options.root / "finished").write_text(json.dumps({"state":result["state"]}))
    finally:
        containers = await asyncio.to_thread(adapter.client.containers.list, all=True,
            filters={"label":"dios.runtime.scope=" + adapter.scope})
        for container in containers:
            await asyncio.to_thread(container.remove, force=True)
        adapter.client.close()


def create(options):
    root = options.root
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.environ.update(DIOS_DATABASE_URL="sqlite+aiosqlite:///" + str(root / "console.sqlite"),
                      DIOS_WORKSPACE_ROOT=str(root / "workspace"), DIOS_RUNTIME_SCOPE="one",
                      DIOS_MANAGED_RUNTIME_LOCK_DIR=str(root / "locks"), DIOS_DOCKER_NETWORK="none",
                      DIOS_SHARED_CLI_ROOT=str(root / "cli"))
    os.environ.pop("DIOS_IMAGE_ADMISSION_FILE", None)
    from app.api.os import (agents, application_contracts, configuration_studio, events, models,
                            mcp_servers, technical_releases)
    from app.config import settings
    from app.db.database import engine, init_db
    from test_runtime_principals import PrincipalTests

    sys.path.insert(0, str(ROOT / "integrations/run-traces"))
    import lab
    f = PrincipalTests()

    @asynccontextmanager
    async def lifespan(app):
        await f.asyncSetUp()
        try:
            settings.access_token = secrets.token_urlsafe(32)
            for router in (agents, application_contracts, configuration_studio, events, models, mcp_servers, technical_releases):
                f.app.include_router(router.router, prefix="/api/os")
            await init_db()
            for role, token in dict(operator=settings.access_token, **f.tokens).items():
                path = root / (role + ".token")
                path.write_text(token)
                path.chmod(0o600)
            async with lab.environment(options.image, options.fixture_image, desktop=options.desktop_relay) as env:
                task = asyncio.create_task(drive(f, options))
                try:
                    item = await env.turn("sample-run")
                    if not item["success"]:
                        raise RuntimeError("Synthetic Service did not complete")
                    await env.trace(item)
                    # Preserve a separate real turn but drop its optional timing row,
                    # as in the legacy observation test. This database is disposable.
                    from app.services.run_traces.service import ServiceTiming
                    legacy = await env.turn("without-timing", user="u1")
                    await env.trace(legacy)
                    async with env.sessions() as db:
                        await db.delete(await db.get(ServiceTiming, legacy["call"]))
                        await db.commit()
                    if task.done():
                        await task
                    (root / "ready").write_text(json.dumps(dict(call=item["call"],legacy=legacy["call"])))
                    yield
                finally:
                    task.cancel()
                    result = (await asyncio.gather(task, return_exceptions=True))[0]
                    if isinstance(result, Exception):
                        raise result
        finally:
            (root / "ready").unlink(missing_ok=True)
            for path in root.glob("*.token"):
                path.unlink()
            await engine.dispose()
            await f.asyncTearDown()

    app = FastAPI(lifespan=lifespan)

    @app.middleware("http")
    async def proxy(request: Request, call_next):
        path = request.url.path.removeprefix("/dios")
        if path == "/api/auth/status":
            return Response('{"access_token_required":true}', media_type="application/json")
        if path.startswith("/api/os/"):
            if request.method != "GET" and not path.startswith("/api/os/runtime/"):
                return Response(status_code=405)
            request.scope["path"] = path
        return await call_next(request)

    app.mount("/dios", StaticFiles(directory=options.dist, html=True))
    app.mount("/", lambda scope, receive, send: f.app(scope, receive, send))
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--port", type=int, default=13505)
    parser.add_argument("--image", required=True)
    parser.add_argument("--fixture-image", required=True)
    parser.add_argument("--desktop-relay", action="store_true")
    args = parser.parse_args()
    args.root = args.root.resolve()
    uvicorn.run(create(args), host="127.0.0.1", port=args.port, log_level="warning")

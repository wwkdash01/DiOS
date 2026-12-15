"""Local Docker rehearsal for a quiesced legacy task and interrupted service calls."""

import argparse
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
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


async def prepare(root, image, stack):
    from docker.errors import NotFound
    from app.db.database import async_session
    from app.models.tables import A2ATask, Agent, AgentRuntime
    from app.runtime.adapter import LaunchSpec
    from app.services import managed_admission, managed_runtime, managed_service_results
    from app.services.managed_service_recovery import CallOwner

    adapter = managed_runtime.managed_adapter()
    client = adapter.client
    if client.api.base_url != "http+docker://localhost" or not image.startswith("sha256:") or client.images.get(image).id != image:
        raise RuntimeError("Provide a fixed local image ID with Python")
    workspace = root / "workspace"
    task, agent, service = secrets.token_hex(16), secrets.token_hex(6), secrets.token_hex(6)
    run = task[:12]
    source = workspace / agent
    source.mkdir(parents=True)
    (workspace / service).mkdir()
    config = f"agent-task-{run}.json"
    (source / config).write_text(json.dumps({"task": {"task": "{}", "output_dir": f"output/events/{run}"}}))
    script = (
        "import pathlib,time\n"
        "p=pathlib.Path('/workspace/release')\n"
        "while not p.exists(): time.sleep(.05)\n"
        f"r=pathlib.Path('/workspace/output/events/{run}/task_result.md')\n"
        "r.parent.mkdir(parents=True,exist_ok=True)\n"
        "r.write_text('Recovered original sample')"
    )
    legacy = await asyncio.to_thread(
        client.containers.run, image, command=["python", "-u", "-c", script], name="dios-run-" + run,
        labels={"dios.run_id":run}, environment={"TASK_CONFIG":"/workspace/" + config},
        volumes={str(source): {"bind":"/workspace", "mode":"rw"}}, network_mode="none",
        user=f"{os.getuid()}:{os.getgid()}", detach=True, auto_remove=False,
    )

    async def cleanup():
        try:
            await asyncio.to_thread(legacy.remove, force=True)
        except NotFound:
            pass

    stack.push_async_callback(cleanup)
    await asyncio.to_thread(legacy.reload)
    before = legacy.attrs["State"]["StartedAt"]
    handle = managed_runtime.handle("service", service)
    if (await adapter.observe(handle)).state != "absent":
        raise RuntimeError("Service handle already exists")
    # Only exercise the managed process lifecycle. Service calls below are synthetic.
    spec = LaunchSpec(image, ("python", "-m", "http.server", "8000"), kind="service", network="none")
    await adapter.start(handle, spec)
    stack.push_async_callback(adapter.remove, handle)
    stack.push_async_callback(adapter.stop, handle)
    async with async_session() as db:
        db.add(Agent(id=agent, name="Original task", mode="task", workspace_path=str(source)))
        db.add(Agent(id=service, name="Test service", mode="service", workspace_path=str(workspace / service)))
        await db.flush()
        db.add(AgentRuntime(agent_id=service, container_id=handle, url="fixture", status="running"))
        db.add(A2ATask(id=task, agent_id=agent, status="working", message={}, artifacts=[]))
        for key in ("complete", "late"):
            db.add(A2ATask(id=key, agent_id=service, status="working", message={}, artifacts=[]))
        await db.commit()
    calls = {}
    for key in ("complete", "late"):
        owner = CallOwner()
        async with async_session() as db:
            calls[key] = await owner.begin(db, service, task_id=key)
        try:
            await managed_admission.dispatch(owner.id)
            if key == "complete":
                await managed_service_results.retain(owner.id, "task", key, "Complete sample", complete=True)
        finally:
            await owner.close("ReadTimeout")

    async def finish():
        while not (root / "release").exists():
            await asyncio.sleep(.1)
        await asyncio.to_thread(legacy.reload)
        if before != legacy.attrs["State"]["StartedAt"] or legacy.status != "running":
            raise RuntimeError("Original process changed")
        (source / "release").touch()
        result = await asyncio.to_thread(legacy.wait, timeout=20)
        if result["StatusCode"] != 0:
            raise RuntimeError("Legacy process failed")
        await managed_service_results.retain(calls["late"], "task", "late", "Late sample", complete=True)
        (root / "released").touch()

    return {"task":task, "native":legacy.id, "calls":calls}, finish


def create(root, dist, image):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.environ.update(DIOS_DATABASE_URL="sqlite+aiosqlite:///" + str(root / "console.sqlite"),
                      DIOS_WORKSPACE_ROOT=str(root / "workspace"), DIOS_RUNTIME_SCOPE="one",
                      DIOS_MANAGED_RUNTIME_LOCK_DIR=str(root / "locks"), DIOS_DOCKER_NETWORK="none",
                      DIOS_SHARED_CLI_ROOT=str(root / "cli"))
    from app.api.os import a2a, agents, events, models, runtime_adoption, upgrade
    from app.config import settings
    from app.db.database import engine, init_db
    from test_runtime_principals import PrincipalTests

    f = PrincipalTests()

    @asynccontextmanager
    async def lifespan(app):
        await f.asyncSetUp()
        try:
            settings.access_token = secrets.token_urlsafe(32)
            settings.host_workspace_root = ""
            settings.runtime_database_url = str(f.db.engine.url)
            for router in (a2a, agents, events, models, runtime_adoption, upgrade):
                f.app.include_router(router.router, prefix="/api/os")
            await init_db()
            for role, token in {"operator":settings.access_token, "reader":f.tokens["b"]}.items():
                path = root / (role + ".token")
                path.write_text(token)
                path.chmod(0o600)
            async with AsyncExitStack() as stack:
                state, finish = await prepare(root, image, stack)
                app.state.native = state["native"]
                task = asyncio.create_task(finish())
                (root / "ready").write_text(json.dumps(state))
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

    @app.middleware("http")
    async def proxy(request: Request, call_next):
        path = request.url.path.removeprefix("/dios")
        if path == "/api/auth/status":
            return Response('{"access_token_required":true}', media_type="application/json")
        if path.startswith("/api/os/"):
            if request.method != "GET":
                if path.startswith("/api/os/runtime/adoptions"):
                    if (await request.json()).get("native_id") != app.state.native:
                        return Response(status_code=400)
                elif not (path.startswith("/api/os/upgrade/") or path == "/api/os/a2a/runtime/reconcile"):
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
    parser.add_argument("--image", required=True)
    parser.add_argument("--port", type=int, default=13498)
    args = parser.parse_args()
    uvicorn.run(create(args.root.resolve(), args.dist, args.image), host="127.0.0.1", port=args.port, log_level="warning")

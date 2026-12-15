"""Isolated native browser fixture. Local Docker, pinned OPA, no external model or credentials."""

import argparse
import asyncio
from contextlib import asynccontextmanager, ExitStack
import json
from pathlib import Path
import secrets
import sys
import time

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]
from app.config import settings
from app.runtime.delegations import Delegations
from app.runtime.docker_adapter import DockerRuntimeAdapter
from app.runtime.worker import Worker, read_profile
from test_runtime_opa_integration import IMAGE
from test_runtime_principals import PrincipalTests

TASK = """
import time, uuid
from dios_sdk import emit, work_input
data = work_input()
sid = str(uuid.uuid4())
emit(dict(type='session', session_id=sid))
emit(dict(type='output', text='sample-1: OK'))
if data['goal'].startswith('Hold'):
    time.sleep(45)
emit(dict(type='result', session_id=sid, result=dict(summary='sample-1: OK', evidence=['fixture:sample-1'])))
"""


async def opa(stack, client, root):
    bundle = root / "bundle"
    bundle.mkdir(mode=0o755)
    (bundle / ".manifest").write_text(json.dumps({"revision": "v1", "roots": ["dios"], "rego_version": 1}))
    (bundle / "delegation.rego").write_bytes((ROOT / "examples/policies/opa-delegation/delegation.rego").read_bytes())
    for path in bundle.iterdir():
        path.chmod(0o444)
    server = client.containers.run(
        client.images.get(IMAGE).id,
        ["run", "--server", "--addr=0.0.0.0:8181", "--log-level=error", "--disable-telemetry", "--bundle", "/policy"],
        volumes={str(bundle): {"bind": "/policy", "mode": "ro"}}, ports={"8181/tcp": ("127.0.0.1", None)},
        detach=True, use_config_proxy=False, cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
    )
    stack.callback(server.remove, force=True)
    server.reload()
    url = "http://127.0.0.1:" + server.ports["8181/tcp"][0]["HostPort"]
    async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
        for _ in range(60):
            try:
                (await client.get(url + "/health")).raise_for_status()
                return dict(kind="opa", url=url + "/v1/data/dios/delegation/allow",
                            bundles={"/policy": "v1"}, timeout_seconds=1)
            except httpx.HTTPError:
                await asyncio.sleep(.2)
    raise RuntimeError("OPA startup failed")


async def prepare(f, root, image, evaluator):
    settings.access_token = secrets.token_urlsafe(32)
    f.profile.update(launch=dict(image=image, command=["python", "-c", TASK], user="10001:10001", network="none"))
    path = f.profiles / "review.json"
    path.write_text(json.dumps(f.profile))
    _, spec = read_profile(path)
    config = f.policy.configuration()
    profile = config["profiles"]["review"]
    profile["profile_digest"] = spec.fingerprint()
    for values in profile["permissions"].values():
        for item in values:
            item["resource_version"] = spec.fingerprint()
    f.policy.path.write_text(json.dumps(config))
    permissions = profile["permissions"]["caller"]
    rows = f.directory["principals"]
    for row in rows.values():
        row["profiles"]["review"]["permissions"] = permissions
    rows["b"]["principal_management"] = {"a": ["principal.read", "principal.set_enabled"]}
    rows["b"]["profiles"]["review"]["actions"] = ["delegation.issue", "delegation.read", "delegation.revoke"]
    rows["c"]["principal_management"] = {"a": ["principal.read"]}
    rows["c"]["profiles"] = {}
    f.save()
    parent = await Delegations(f.console.store).issue(
        "parent", subject=rows["a"]["subject"], actor=rows["b"]["actor"], permissions=permissions,
        expires_at=time.time() + 1800, policy_evaluator=evaluator,
    )
    for role, token in f.tokens.items():
        path = root / (role + ".token")
        path.write_text(token)
        path.chmod(0o600)
    (root / "ready").write_text(json.dumps(dict(parent=parent["id"], permissions=permissions,
                                                image=image, opa=IMAGE, digest=spec.fingerprint())))
    return spec


def create(root, dist, image):
    root.mkdir(parents=True, exist_ok=False, mode=0o700)
    f = PrincipalTests()

    @asynccontextmanager
    async def lifespan(app):
        await f.asyncSetUp()
        try:
            with ExitStack() as stack:
                adapter = DockerRuntimeAdapter("one")
                stack.callback(adapter.client.close)
                if adapter.client.api.base_url != "http+docker://localhost":
                    raise RuntimeError("Local Docker required")
                evaluator = await opa(stack, adapter.client, root)
                spec = await prepare(f, root, adapter.client.images.get(image).id, evaluator)
                worker = Worker(f.console.store, adapter, "review", spec, f.console.provider,
                                authorization_verifier=f.verifier, poll_interval=.3, timeout=65)
                stop = asyncio.Event()

                async def loop():
                    while not stop.is_set():
                        await worker.once()
                        await asyncio.sleep(.4)

                task = asyncio.create_task(loop())
                try:
                    yield
                finally:
                    stop.set()
                    await task
        finally:
            (root / "ready").unlink(missing_ok=True)
            for path in root.glob("*.token"):
                path.unlink()
            await f.asyncTearDown()

    app = FastAPI(lifespan=lifespan)

    @app.middleware("http")
    async def proxy(request: Request, call_next):
        path = request.url.path.removeprefix("/dios")
        if path == "/api/auth/status":
            return Response('{"access_token_required":true}', media_type="application/json")
        if path.startswith("/api/os/runtime/"):
            request.scope["path"] = path
        return await call_next(request)

    app.mount("/dios", StaticFiles(directory=dist, html=True))
    app.mount("/", lambda scope, receive, send: f.app(scope, receive, send))
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--port", type=int, default=13492)
    args = parser.parse_args()
    uvicorn.run(create(args.root.resolve(), args.dist, args.image), host="127.0.0.1", port=args.port,
                log_level="warning")

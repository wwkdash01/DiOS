"""Disposable operator console with only loopback routes for release rehearsals."""

import argparse
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import time
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]


async def packages(f):
    from app.runtime.execution_revisions import compile_profile
    from app.runtime.package_lock import resolve
    from app.runtime.package_payloads import tree_descriptor
    from app.runtime.revisions import Revisions
    from test_package_catalog import PackageCatalogTests
    from test_package_lock import requirement
    from test_execution_revisions import profile

    await PackageCatalogTests.seed(f)
    row = f.entries[0]
    lock = resolve([row["manifest"]], [requirement("agent")])
    raw = profile(mode="e2ag")
    raw["package_lock"] = lock
    raw["packaged_mounts"] = [tree_descriptor(lock)]
    saved = await Revisions(f.db, "one").create("locked", compile_profile(raw), actor="operator")
    return {"digest":row["digest"], "revision":saved["revision"]["id"]}


async def images(f, options):
    from app.runtime.execution_revisions import compile_profile, load_profile
    from app.runtime.image_admission.manager import Admissions
    from app.runtime.revisions import Revisions
    from joserfc.jwk import ECKey
    from test_image_admission import AdmissionTests

    root = options.root
    raw = deepcopy(f.profile)
    raw["launch"] = dict(image=options.image, command=["python", "-m", "dual_agent", "task"])
    saved = await Revisions(f.db, "one").create("demo", compile_profile(raw), actor="operator")
    ref = saved["revision"]["id"]
    _, profile, spec, _, _ = await load_profile(f.db, "one", ref)
    f.key = ECKey.generate_key()
    machine = secrets.token_urlsafe(32)
    config = dict(version=1, scope="one", fixture_image=options.fixture_image,
                  runner_public_key=f.key.as_pem(private=False).decode(),
                  runner_token_sha256=hashlib.sha256(machine.encode()).hexdigest(), candidates=[
                      dict(id="demo", revision_ref=ref, profile_id=profile, image=spec.image, profile_digest=spec.fingerprint())])
    file = f.root / "images.json"
    file.write_text(json.dumps(config))
    os.environ["DIOS_IMAGE_ADMISSION_FILE"] = str(file)
    manager = Admissions(f.db, "one")
    key = f.root / "runner.pem"
    token = f.root / "runner.token"
    key.write_bytes(f.key.as_pem(private=True))
    token.write_text(machine)
    key.chmod(0o600)
    token.chmod(0o600)

    async def probe(name):
        # A separate machine process claims the fresh job and performs every check on Docker.
        output = root / name
        cmd = [sys.executable, str(ROOT / "integrations/image-admission/run.py"),
               "--url", f"http://127.0.0.1:{options.port}", "--fixture-image", options.fixture_image,
               "--token-file", str(token), "--key-file", str(key), "--output", str(output), "--once"]
        if options.desktop_relay:
            cmd.append("--desktop-relay")
        process = await asyncio.create_subprocess_exec(*cmd)
        try:
            code = await process.wait()
        finally:
            if process.returncode is None:
                await process.wait()
        if code not in (0, 1):
            raise RuntimeError("Runner unavailable")

    async def run():
        for index, (request, done) in enumerate((("start", "reported"), ("verify","verified"))):
            while not (root / request).exists():
                await asyncio.sleep(.1)
            if options.policy_test:
                # No external runner and no real candidate, even if image flags are present.
                with patch.object(f.db, "now", return_value=time.time() - 111) as f.clock:
                    job = await manager.claim()
                    def fail(claim):
                        claim["observations"]["S03"]["facts"].update(calls=0)
                    signed = AdmissionTests.sign(f, job, None if index else fail)
                    await manager.finish("demo", signed)
            else:
                await probe("runner-" + str(index + 1) + ".json")
            (root / done).touch()

    return {"package":await packages(f), "revision":ref, "image":options.image, "policyTest":options.policy_test}, run


# The synthetic commands are pinned before the browser is started.
HEALTH = """
import json
print(json.dumps(dict(type="session", session_id="health")))
print(json.dumps(dict(type="result", session_id="health", result={"summary":"healthy","evidence":["fixture:source"]})))
"""
SUGGEST = """
import json,os
sample = json.loads(os.environ["DIOS_WORK_INPUT"])["sample"]
draft = sample["configuration"]
draft["console"]["description"] = "Reviewed example"
proposal = dict(base_digest=sample["base_digest"], configuration=draft)
print(json.dumps(dict(type="session", session_id="proposal")))
result = dict(summary="Update description", evidence=["fixture:source"], review_status="pending_review", configuration_proposal=proposal)
print(json.dumps(dict(type="result", session_id="proposal", result=result)))
"""


async def releases(f, options):
    from app.config import settings
    from app.runtime.application_contracts import INTERFACES
    from app.runtime.docker_adapter import DockerRuntimeAdapter
    from app.runtime.execution_revisions import compile_profile, load_profile
    from app.runtime.revisions import Revisions
    from app.runtime.store import digest
    from app.runtime.worker import Worker, read_profile
    from app.services.configuration_studio import KIND
    from work_auth_fixtures import policy_fixture

    root = options.root
    class ObservedDocker(DockerRuntimeAdapter):
        async def start(self, handle, spec):
            result = await super().start(handle, spec)
            self.observation = await asyncio.to_thread(self._get, handle)
            return result

    adapter = (ObservedDocker if options.image_pair else DockerRuntimeAdapter)(secrets.token_hex(16))
    if adapter.client.api.base_url != "http+docker://localhost" or adapter.client.images.get(options.image).id != options.image:
        raise RuntimeError("Use a fixed local Docker image")
    pair = options.image_pair
    if pair:
        from release_image_pair import COMMAND, validate
        validate(adapter.client, pair)
    repo = Revisions(f.db, "one")
    policy = f.policy.configuration()
    trusted = {}

    def authorize(raw):
        name, spec = read_profile("rehearsal", value=raw, package_revision=True)
        sub = f.root / name
        sub.mkdir()
        source, _ = policy_fixture(sub, name, spec)
        policy["profiles"][name] = source.configuration()["profiles"][name]
        return spec

    async def publish(raw):
        saved = await repo.create(secrets.token_hex(12), compile_profile(raw), actor="operator")
        return saved["revision"]["id"]

    raw = deepcopy(f.profile)
    raw["launch"] = dict(image=options.image, command=["python", "-c", HEALTH], network="none")
    if pair:
        raw["launch"]["command"] = COMMAND
    raw["console"].pop("input_catalog")
    catalog = json.loads(f.input_catalog.read_text())
    catalog.update(requires_e2ag=True, result_schema={"type":"object","required":["summary"],
                   "properties":{"summary":{"type":"string"}}})
    raw["console"]["input_catalog_data"] = catalog
    trusted["review"] = authorize(raw)
    pointer = dict(id="review", deployment_id="test-agent", enabled=True) if pair else raw
    (f.profiles / "review.json").write_text(json.dumps(pointer))
    first = await publish(raw)
    candidate = deepcopy(raw)
    candidate["console"]["description"] = "Candidate example"
    if pair:
        candidate["launch"]["image"] = pair["images"][1]["id"]
        _, spec = read_profile("rehearsal", value=candidate, package_revision=True)
        sub = f.root / "candidate"
        sub.mkdir()
        variant, _ = policy_fixture(sub, "review", spec)
        policy["profiles"]["review"]["revisions"] = {spec.fingerprint(): variant.configuration()["profiles"]["review"]}
    second = await publish(candidate)
    if pair:
        pins = {first: trusted["review"].fingerprint(), second: spec.fingerprint()}
    assistant = deepcopy(raw)
    assistant["id"] = "studio-assistant"
    assistant["launch"]["command"] = ["python", "-c", SUGGEST]
    assistant["console"].update(input_kind=KIND, name="Fixture assistant",
        input_catalog_data=json.loads((ROOT / "examples/runtime/studio-inputs.json").read_text()))
    trusted["studio-assistant"] = authorize(assistant)
    (f.profiles / "assistant.json").write_text(json.dumps(assistant))
    application = deepcopy(raw)
    application["id"] = "app-review"
    app_catalog = application["console"]["input_catalog_data"]
    app_catalog.setdefault("schema", {"type":"object"})
    application["application_contract"] = {
        "schema_version":1, "id":"external-reference", "version":"1.0.0", "deployment":"independent",
        "requires":dict.fromkeys([*INTERFACES, "worker-jsonl"], ">=1,<2"),
        "input":{"kind":application["console"]["input_kind"], "schema_digest":"sha256:" + digest(app_catalog["schema"]),
                 "result_schema_digest":"sha256:" + digest(catalog["result_schema"])}}
    authorize(application)
    app_ref = await publish(application)
    (f.profiles / "app.json").write_text(json.dumps(dict(id="app-review", revision_ref=app_ref, enabled=True)))
    base = f"http://127.0.0.1:{options.port}"
    external = deepcopy(raw)
    external.pop("launch")
    external.update(id="remote", bridge="a2a-0.3-jsonrpc", remote=dict(endpoint=base + "/rpc",
                    card_url=base + "/card", artifact_prefix=base + "/artifacts/", skill_id="remote-task",
                    allow_loopback_http=True))
    authorize(external)
    remote_ref = await publish(external)
    f.policy.path.write_text(json.dumps(policy))
    approver = secrets.token_urlsafe(32)
    settings.runtime_approvers_file = str(f.root / "approvers.json")
    Path(settings.runtime_approvers_file).write_text(json.dumps(dict(version=1, approvers=[
        dict(subject="reviewer:independent", token_sha256=hashlib.sha256(approver.encode()).hexdigest(),
             enabled=True, scopes=["one"], tools=["studio.publish", "environment.test.promote"])])))
    f.tokens["approver"] = approver

    async def run():
        try:
            while True:
                request = root / "work"
                while not request.exists():
                    await asyncio.sleep(.1)
                ref = request.read_text()
                request.unlink()
                if ref == "assistant" and not pair:
                    name = "studio-assistant"
                    spec = trusted[name]
                    ref = None
                else:
                    _, name, spec, _, _ = await load_profile(f.db, "one", ref)
                    expected = pins.get(ref) if pair else trusted["review"].fingerprint()
                    if name != "review" or spec.fingerprint() != expected:
                        raise RuntimeError("Only the pinned rehearsal command may run")
                if pair:
                    adapter.observation = None
                result = await Worker(f.console.store, adapter, name, spec, f.console.provider,
                    authorization_verifier=f.verifier, revision_ref=ref, poll_interval=.05).once()
                receipt = dict(id=result.get("id"), state=result["state"])
                if pair and receipt["state"] == "succeeded":
                    run = await f.console.store.get(receipt["id"])
                    attempt = run["attempts"][-1]
                    container = adapter.observation
                    if container.attrs["Image"] != spec.image or container.attrs["HostConfig"]["NetworkMode"] != "none":
                        raise RuntimeError("Unexpected Docker execution")
                    receipt.update(image=container.attrs["Image"], container=container.id,
                                   network="none", attempt=attempt["id"], profile_digest=spec.fingerprint(),
                                   deployment=run["input"].get("deployment_id"), revision=run["input"]["revision_ref"])
                (root / "receipt").write_text(json.dumps(receipt))
                (root / "receipt").replace(root / "finished")
        finally:
            containers = await asyncio.to_thread(adapter.client.containers.list, all=True,
                filters={"label":"dios.runtime.scope=" + adapter.scope})
            for container in containers:
                await asyncio.to_thread(container.remove, force=True)
            adapter.client.close()

    return {"app":app_ref, "first":first, "second":second, "remote":remote_ref,
            "pair":pair, "sample":catalog["inputs"][0], "image":options.image}, run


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

    f = PrincipalTests()

    @asynccontextmanager
    async def lifespan(app):
        await f.asyncSetUp()
        try:
            settings.access_token = secrets.token_urlsafe(32)
            for router in (agents, application_contracts, configuration_studio, events, models, mcp_servers, technical_releases):
                f.app.include_router(router.router, prefix="/api/os")
            await init_db()
            for role, actions in (("a", ["run.read"]), ("b", [])):
                f.directory["principals"][role]["profiles"]["review"] = dict(actions=actions, permissions=[])
            f.save()
            state, worker = await (images(f, options) if options.fixture_image else releases(f, options))
            for role, token in dict(operator=settings.access_token, **f.tokens).items():
                path = root / (role + ".token")
                path.write_text(token)
                path.chmod(0o600)
            job = asyncio.create_task(worker())
            (root / "ready").write_text(json.dumps(state))
            try:
                yield
            finally:
                job.cancel()
                result = (await asyncio.gather(job, return_exceptions=True))[0]
                if isinstance(result, Exception):
                    raise result
        finally:
            (root / "ready").unlink(missing_ok=True)
            for path in root.glob("*.token"):
                path.unlink()
            await engine.dispose()
            await f.asyncTearDown()

    app = FastAPI(lifespan=lifespan)

    @app.get("/card")
    async def card():
        return dict(name="Remote", description="Loopback fixture", version="1", protocolVersion="0.3.0",
                    url=f"http://127.0.0.1:{options.port}/rpc", capabilities={"streaming":False},
                    defaultInputModes=["application/json"], defaultOutputModes=["application/json"],
                    skills=[dict(id="remote-task", name="Task", description="Task", tags=[])])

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
    parser.add_argument("--image")
    parser.add_argument("--image-pair", type=Path)
    parser.add_argument("--policy-test", action="store_true")
    parser.add_argument("--fixture-image")
    parser.add_argument("--desktop-relay", action="store_true")
    parser.add_argument("--port", type=int, default=13499)
    args = parser.parse_args()
    if args.image_pair:
        if not os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock").startswith("unix://"):
            parser.error("Require a local Unix socket")
        if args.image or args.fixture_image or args.desktop_relay or args.policy_test:
            parser.error("Image pair is a separate technical release test")
        args.image_pair = json.loads(args.image_pair.read_text())
        args.image = args.image_pair["images"][0]["id"]
    elif args.policy_test:
        args.image = "sha256:" + "1" * 64
        args.fixture_image = "sha256:" + "2" * 64
    elif not args.image:
        parser.error("Pass a local image ID")
    args.root = args.root.resolve()
    uvicorn.run(create(args), host="127.0.0.1", port=args.port, log_level="warning")

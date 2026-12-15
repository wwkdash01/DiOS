"""Disposable, loopback-only Service installation with a separately pinned fixture."""

import asyncio
import json
import os
import secrets
import socket
import sys
import tempfile
import time
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from fastapi import FastAPI
from joserfc import jwt
from joserfc.jwk import ECKey
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "dual-mode/service"))
import check as lab

AGENTS = (lab.AGENT, "demo-next")


def ms(start):
    return round(1000 * (time.monotonic() - start), 3)


class Lab:
    def __init__(self, stack, root, image, fixture, desktop):
        self.image, self.fixture, self.root = image, fixture, root
        network = self.network = "trace-" + secrets.token_hex(8)
        self.adapter = lab.DockerRuntimeAdapter(network + ":managed")
        client = self.adapter.client
        stack.callback(client.close)
        if (
            client.api.base_url != "http+docker://localhost"
            or image == fixture
            or any(client.images.get(key).id != key for key in (image, fixture))
        ):
            raise ValueError("distinct pinned local images required")
        self.platform = (
            client.images.get(image).attrs["Os"]
            + "/"
            + client.images.get(image).attrs["Architecture"]
        )
        bridge = client.networks.create(network, internal=True)
        stack.callback(bridge.remove)
        profiles, vault, self.key = lab.configure(root, network)
        document = json.loads(Path(profiles).read_text())
        document["agents"][AGENTS[1]] = document["agents"][lab.AGENT]
        lab.write(Path(profiles), document)
        self.model = client.containers.run(
            fixture,
            ["python", "-c", (HERE / "model.py").read_text()],
            network=network,
            name=network,
            user="10001:10001",
            cap_drop=["ALL"],
            read_only=True,
            security_opt=["no-new-privileges:true"],
            use_config_proxy=False,
            detach=True,
            volumes={str(self.key): {"mode": "ro", "bind": "/run/secrets/model_key"}},
        )
        stack.callback(self.model.remove, force=True)
        if desktop:
            lab.desktop_relay(stack, self.adapter, fixture, network)
        for key, value in {
            "workspace_root": root,
            "host_workspace_root": "",
            "runtime_scope": network,
            "managed_runtime_lock_dir": str(root / "locks"),
            "runtime_secrets_file": vault,
            "managed_runtime_user": "10001:10001",
            "diagent_service_image": image,
            "docker_network": network,
            "managed_runtime_memory_bytes": 1024**3,
        }.items():
            stack.enter_context(patch.object(lab.settings, key, value))
        stack.enter_context(
            patch.object(
                lab.managed_runtime, "managed_adapter", return_value=self.adapter
            )
        )
        self.credentials = {}
        policy = {"applications": {}}
        for app in ("app-a", "app-b"):
            signer, token = ECKey.generate_key(), secrets.token_urlsafe(32)
            self.credentials[app] = (signer, token)
            policy["applications"][app] = {
                "issuer": app,
                "audience": "local",
                "token_sha256": lab.digest(token),
                "public_key": signer.as_pem(private=False).decode(),
                "agents": {agent: {f"u{i}": {} for i in range(12)} for agent in AGENTS},
            }
        path = lab.write(root / "policy.json", policy)
        stack.enter_context(
            patch.dict(
                os.environ,
                DIOS_SERVICE_POLICY_FILE=path,
                DIOS_SERVICE_PROFILES_FILE=profiles,
            )
        )
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{root}/app.sqlite")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        stack.enter_context(patch.object(lab.database, "async_session", self.sessions))
        self.handles = []

    async def setup(self):
        async with self.engine.begin() as c:
            await c.run_sync(lab.database.Base.metadata.create_all)
        async with self.sessions() as db:
            for agent in AGENTS:
                handle = lab.managed_runtime.handle("service", agent)
                lab.check(
                    (await self.adapter.observe(handle)).state == "absent",
                    "HANDLE_EXISTS",
                )
                self.handles.append(handle)
                db.add(
                    lab.Agent(
                        id=agent,
                        name=agent,
                        model="demo",
                        skills=["check"],
                        workspace_path=str(self.root / agent),
                    )
                )
            await db.commit()

    async def close(self):
        await self.engine.dispose()
        for handle in self.handles:
            current = await self.adapter.observe(handle)
            if current.alive:
                await self.adapter.stop(handle)
            if current.state != "absent":
                await self.adapter.remove(handle)

    def logs(self):
        return [
            json.loads(line)
            for line in self.model.logs(stdout=True, stderr=False).splitlines()
        ]

    def headers(self, run, app, agent, user, action):
        now = int(time.time())
        signer, token = self.credentials[app]
        claims = {
            "iss": app,
            "aud": "local",
            "sub": user,
            "app_id": app,
            "agent_id": agent,
            "thread_id": user,
            "run_id": run,
            "iat": now,
            "exp": now + 90,
            "jti": secrets.token_hex(16),
            "action": action,
        }
        return {
            "Authorization": "Bearer " + token,
            "X-User-Assertion": jwt.encode({"alg": "ES256"}, claims, signer),
        }

    async def turn(self, run, app="app-a", agent=lab.AGENT, user="u0"):
        path = f"/v1/agents/{agent}/runs"
        data = {
            "protocolVersion": "1.0",
            "threadId": user,
            "runId": run,
            "messages": [{"role": "user", "id": "one", "content": "Test the sample."}],
        }
        headers = self.headers(run, app, agent, user, "run")
        first = None
        events = []
        text = ""
        started = time.monotonic()
        async with self.client.stream(
            "POST", path, json=data, headers=headers
        ) as response:
            response.raise_for_status()
            call = response.headers["x-call-id"]
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:])
                events.append(event["type"])
                if event["type"] == "TEXT_MESSAGE_CONTENT":
                    text += event["delta"]
                    if first is None:
                        first = ms(started)
        return {
            "run": run,
            "app": app,
            "agent": agent,
            "user": user,
            "call": call,
            "first_ms": first,
            "total_ms": ms(started),
            "events": events,
            "success": bool(
                events and events[-1] == "RUN_FINISHED" and text == "accepted"
            ),
        }

    async def trace(self, item):
        run, agent, user, app = (item[k] for k in ("run", "agent", "user", "app"))
        for _ in range(30):
            reply = await self.client.post(
                f"/v1/agents/{agent}/runs/{run}/trace",
                headers=self.headers(run, app, agent, user, "trace"),
                json={"threadId": user},
            )
            data = reply.raise_for_status().json()
            if data["duration_ms"] is not None:
                lab.check(data["call_id"] == item["call"], "WRONG_CALL")
                return data
            await asyncio.sleep(0.05)
        raise TimeoutError


@asynccontextmanager
async def environment(image, fixture_image, desktop=False):
    with (
        tempfile.TemporaryDirectory() as tmp,
        ExitStack() as stack,
        socket.socket() as sock,
    ):
        env = Lab(stack, Path(tmp).resolve(), image, fixture_image, desktop)
        try:
            await env.setup()
            app = FastAPI()
            app.include_router(lab.router)
            sock.bind(("127.0.0.1", 0))
            server = uvicorn.Server(
                uvicorn.Config(app, access_log=False, log_level="error", lifespan="off")
            )
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(10):
                    while not server.started:
                        await asyncio.sleep(0.02)
                async with httpx.AsyncClient(
                    base_url="http://127.0.0.1:" + str(sock.getsockname()[1]),
                    trust_env=False,
                    timeout=90,
                ) as client:
                    env.client = client
                    yield env
            finally:
                server.should_exit = True
                await task
        finally:
            await env.close()

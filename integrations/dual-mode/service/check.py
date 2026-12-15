"""Qualify a locally loaded Service template without touching an installed DiOS database."""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI
from joserfc import jwt
from joserfc.jwk import ECKey
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "backend"))
from app.api.service_runs import router
from app.config import settings
from app.db import database
from app.models.tables import Agent, LLMModel, ManagedServiceCall
from app.runtime.docker_adapter import DockerRuntimeAdapter
from app.services import managed_runtime
from app.services.service_runs.identity import Turn, digest

AGENT = "demo-front"


def check(condition, code):
    if not condition:
        raise AssertionError(code)


def source(path):
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def write(path, data, mode=0o600):
    path.write_text(json.dumps(data))
    path.chmod(mode)
    return str(path)


def configure(root, network, *, tools=(), gateway=None):
    config = root / "agent.json"
    data = {
        "provider": "openai",
        "model": "demo",
        "base_url": f"http://{network}:8080/v1",
        "tools": list(tools),
        "skills": ["check"],
    }
    if gateway:
        data["tool_gateway"] = gateway
    write(config, data, 0o444)
    skill = root / "SKILL.md"
    skill.write_text(
        "---\nname: check\ndescription: Read the sample\n---\nRead only this sample.\n"
    )
    skill.chmod(0o444)
    key = root / "model-key"
    key.write_text(secrets.token_urlsafe(32))
    key.chmod(0o444)
    vault = write(
        root / "vault.json",
        {
            "version": 1,
            "secrets": {
                "model/demo": {
                    **source(key),
                    "version": "v1",
                    "profiles": ["front-service"],
                    "scope": network,
                    "state": "active",
                }
            },
        },
    )
    binding = {
        "profile_id": "front-service",
        "config": source(config),
        "skills": {"check": source(skill)},
        "secret": {"ref": "model/demo", "version": "v1"},
    }
    profiles = write(root / "profiles.json", {"version": 1, "agents": {AGENT: binding}})
    return profiles, vault, key


def auxiliary(stack, client, image, network, script, *args, **kwargs):
    service = client.containers.run(
        image,
        ["python", "-c", (HERE / script).read_text(), *args],
        network=network,
        detach=True,
        read_only=True,
        user="10001:10001",
        cap_drop=["ALL"],
        use_config_proxy=False,
        security_opt=["no-new-privileges:true"],
        **kwargs,
    )
    stack.callback(service.remove, force=True)
    return service


def desktop_relay(stack, adapter, image, network):
    endpoint = adapter.endpoint
    publish = adapter.client.networks.create(network + "-loopback")
    stack.callback(publish.remove)
    urls = {}

    async def address(handle, port):
        internal = await endpoint(handle, port)
        if internal not in urls:
            relay = auxiliary(
                stack,
                adapter.client,
                image,
                publish.name,
                "relay.py",
                urlsplit(internal).hostname,
                ports={"8090/tcp": ("127.0.0.1", None)},
            )
            adapter.client.networks.get(network).connect(relay)
            relay.reload()
            mapping = relay.ports["8090/tcp"][0]
            check(mapping["HostIp"] == "127.0.0.1", "RELAY_NOT_PRIVATE")
            urls[internal] = "http://127.0.0.1:" + mapping["HostPort"]
        return urls[internal]

    stack.enter_context(patch.object(adapter, "endpoint", address))


async def probe(stack, root, image, desktop):
    network = "service-" + secrets.token_hex(8)
    adapter = DockerRuntimeAdapter(network + ":managed")
    client = adapter.client
    stack.callback(client.close)
    check(client.images.get(image).id == image, "PINNED_IMAGE_REQUIRED")
    bridge = client.networks.create(network, internal=True)
    stack.callback(bridge.remove)
    profiles, vault, key = configure(root, network)
    auxiliary(
        stack,
        client,
        image,
        network,
        "model.py",
        name=network,
        volumes={str(key): {"bind": "/run/secrets/model_key", "mode": "ro"}},
    )
    if desktop:
        desktop_relay(stack, adapter, image, network)
    for name, value in {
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
        stack.enter_context(patch.object(settings, name, value))
    stack.enter_context(
        patch.object(managed_runtime, "managed_adapter", return_value=adapter)
    )
    signer = ECKey.generate_key()
    token = secrets.token_urlsafe(32)
    policy = write(
        root / "policy.json",
        {
            "applications": {
                "demo": {
                    "issuer": "local",
                    "audience": "service",
                    "token_sha256": digest(token),
                    "public_key": signer.as_pem(private=False).decode(),
                    "agents": {AGENT: {"a": {}, "b": {}}},
                }
            }
        },
    )
    stack.enter_context(
        patch.dict(
            os.environ,
            DIOS_SERVICE_POLICY_FILE=policy,
            DIOS_SERVICE_PROFILES_FILE=profiles,
        )
    )
    engine = create_async_engine(f"sqlite+aiosqlite:///{root}/test.sqlite")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    stack.enter_context(patch.object(database, "async_session", sessions))
    handle = managed_runtime.handle("service", AGENT)
    check((await adapter.observe(handle)).state == "absent", "HANDLE_EXISTS")
    try:
        async with engine.begin() as db:
            await db.run_sync(database.Base.metadata.create_all)
        async with sessions() as db:
            db.add(
                Agent(
                    id=AGENT,
                    name="Demo",
                    model="demo",
                    skills=["check"],
                    workspace_path=str(root / "workspace"),
                )
            )
            db.add(
                LLMModel(
                    name="other",
                    model="unrelated",
                    api_key=secrets.token_urlsafe(),
                    base_url="http://unused.invalid",
                )
            )
            await db.commit()
        app = FastAPI()
        app.include_router(router)
        results = []
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        ) as backend:
            for user in ["a", "b"]:
                now = int(time.time())
                claims = {
                    "iss": "local",
                    "aud": "service",
                    "sub": user,
                    "app_id": "demo",
                    "agent_id": AGENT,
                    "thread_id": user,
                    "run_id": "run-" + user,
                    "iat": now,
                    "exp": now + 90,
                    "jti": "once-" + user,
                }
                data = {
                    "protocolVersion": "1.0",
                    "threadId": user,
                    "runId": claims["run_id"],
                    "messages": [
                        {
                            "role": "user",
                            "id": "user-" + user,
                            "content": "Test the sample.",
                        }
                    ],
                }
                headers = {
                    "Authorization": "Bearer " + token,
                    "X-User-Assertion": jwt.encode({"alg": "ES256"}, claims, signer),
                }
                result = await backend.post(
                    f"/v1/agents/{AGENT}/runs", json=data, headers=headers
                )
                check(result.status_code == 200, "SERVICE_REQUEST_DENIED")
                events = [
                    json.loads(line[6:]) for line in result.text.splitlines() if line
                ]
                results.append([e["type"] for e in events])
                check(
                    events[-1]["type"] == "RUN_FINISHED" and "accepted" in result.text,
                    events[-1].get("code", "SERVICE_NOT_COMPLETE"),
                )
        async with sessions() as db:
            instances = (await db.scalars(select(Turn.instance))).all()
            states = (await db.scalars(select(ManagedServiceCall.state))).all()
        check(
            len(instances) == 2
            and len(set(instances)) == 1
            and states == ["completed", "completed"],
            "SERVICE_NOT_REUSED",
        )
        container = client.containers.get(instances[0].split(":")[0])
        mounts = {
            m["Destination"]: m["RW"]
            for m in container.attrs["Mounts"]
            if m["Type"] == "bind"
        }
        check(
            mounts
            == {
                "/opt/dios/agent.json": False,
                "/opt/dios/skills/check/SKILL.md": False,
                "/run/secrets/model_key": False,
            },
            "UNEXPECTED_MOUNTS",
        )
        check(not (root / "workspace").exists(), "LEGACY_WORKSPACE_WRITTEN")
        return {
            "image": image,
            "internal_network": True,
            "desktop_relay": desktop,
            "events": results,
            "instances": 1,
            "mount_rw": mounts,
            "readonly_root": container.attrs["HostConfig"]["ReadonlyRootfs"],
            "legacy_workspace_written": False,
            "tool_gateway": False,
        }
    finally:
        await engine.dispose()
        observed = await adapter.observe(handle)
        if observed.alive:
            await adapter.stop(handle)
        if observed.state != "absent":
            await adapter.remove(handle)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--desktop-relay", action="store_true")
    opts = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as cleanup:
        report = asyncio.run(
            probe(cleanup, Path(tmp).resolve(), opts.image, opts.desktop_relay)
        )
        print(json.dumps(report, indent=2))

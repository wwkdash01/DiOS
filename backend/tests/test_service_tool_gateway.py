"""A real Service grant, SQLite claim, Streamable HTTP and isolated upstream."""

import asyncio
import hashlib
import json
import os
import tempfile
import time
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from app.config import settings
from app.db import database
from app.models.tables import ManagedServiceCall
from app.runtime.store import digest
from app.services import managed_runtime
from app.services.e2ag import verify_audit_chain
from app.services.service_runs import identity
from app.services.service_tool_gateway import install_gateway
from app.services.service_tool_gateway.audit import ServiceToolEvent
from fastapi import FastAPI
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


class Upstream:
    def __init__(self):
        self.calls = []
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.bad = False

    @asynccontextmanager
    async def open(self, registration, headers):
        owner = self

        class Channel:
            async def call(self, name, args, request_id):
                owner.calls.append((headers, name, args))
                owner.started.set()
                if args.get("text") == "slow":
                    try:
                        await asyncio.sleep(20)
                    finally:
                        owner.cancelled.set()
                if getattr(owner, "echo", False):
                    return {
                        "content": [
                            {
                                "type": "text",
                                "text": headers["X-Workbench-Gateway-Secret"],
                            }
                        ]
                    }
                if owner.bad:
                    return {"content": "wrong"}
                return {"isError": False, "content": [{"type": "text", "text": "done"}]}

        yield Channel()


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.profile = SimpleNamespace(
            digest="test", config=SimpleNamespace(tools=["lookup", "submit"])
        )
        self.enterContext(
            patch(
                "app.services.service_profiles.read_profile", return_value=self.profile
            )
        )
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        engine = create_async_engine(
            "sqlite+aiosqlite:///" + str(self.root / "gateway.sqlite")
        )
        self.addAsyncCleanup(engine.dispose)
        session = async_sessionmaker(engine, expire_on_commit=False)
        self.enterContext(patch.object(database, "async_session", session))
        self.enterContext(
            patch.object(settings, "managed_runtime_lock_dir", str(self.root))
        )
        self.enterContext(
            patch.object(identity, "instance", AsyncMock(return_value="instance"))
        )
        async with engine.begin() as c:
            await c.run_sync(database.Base.metadata.create_all)
        file = self.root / "service.json"
        self.enterContext(patch.dict(os.environ, DIOS_SERVICE_POLICY_FILE=str(file)))
        self.users = {"a": {"provider": "ref-a"}, "b": {"provider": "ref-b"}, "c": {}}
        app = identity.Application(
            token_sha256="0" * 64,
            issuer="local",
            audience="service",
            public_key="fixture",
            agents={"agent": self.users},
        )
        file.write_text(identity.Policy(applications={"app": app}).model_dump_json())
        async with session() as db:
            for subject, grants in self.users.items():
                call = "call-" + subject
                await self.enterAsyncContext(
                    managed_runtime.exclusive("service-call:" + call)
                )
                db.add(
                    ManagedServiceCall(
                        id=call,
                        agent_id="agent",
                        scope=settings.runtime_scope,
                        dispatched=True,
                    )
                )
                turn = identity.Turn(
                    call_id=call,
                    scope=settings.runtime_scope,
                    app_id="app",
                    agent_id="agent",
                    iss="local",
                    sub=subject,
                    thread_id="thread-" + subject,
                    run_id="run-" + subject,
                    grants=grants,
                    token_hash=identity.digest("opaque-" + subject),
                    exp=int(time.time() + 90),
                    instance="instance",
                )
                turn.policy_hash = identity.fingerprint(app, turn)
                db.add(turn)
            await db.commit()
        catalog = self.root / "catalog.json"
        resources = {}
        tools = {}
        for name in ("lookup", "submit"):
            impl = {
                "transport": "mcp-http",
                "name": name,
                "url": "http://localhost:11111/mcp",
                "approval_required": False,
                "input_schema": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "additionalProperties": False,
                },
                "result_schema": {
                    "type": "object",
                    "properties": {"content": {"type": "array"}},
                    "required": ["content"],
                },
            }
            permission = {
                "action": "tool.read" if name == "lookup" else "tool.invoke",
                "resource_kind": "mcp_tool",
                "resource_id": "provider/" + name,
                "resource_version": digest(impl),
                "constraint_revision": "v1",
            }
            tools[name] = dict(impl, enabled=True, permission=permission)
            resources[name] = {
                "audience": "provider",
                "description": "Example",
                "permission": digest(permission),
            }
        catalog.write_text(json.dumps({"version": 1, "tools": tools}))
        both = [x["permission"] for x in resources.values()]
        bindings = {}
        for user in ("a", "b"):
            path = self.root / user
            path.write_text("credential-" + user)
            bindings["ref-" + user] = {
                "app_id": "app",
                "iss": "local",
                "sub": user,
                "agent_id": "agent",
                "audience": "provider",
                "token_file": str(path),
                "token_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "allow": both if user == "a" else both[:1],
            }
        self.policy = {
            "version": 1,
            "allowed_hosts": ["127.0.0.1:*"],
            "catalog_file": str(catalog),
            "resources": resources,
            "bindings": bindings,
            "agents": {"agent": both},
            "applications": {"app": both},
        }
        self.config = self.root / "tools.json"
        self.save()
        self.app = FastAPI()
        install_gateway(self.app, self.config)
        self.gateway = self.app.router.routes[-1].endpoint
        self.gateway.transport = self.upstream = Upstream()

    def save(self):
        self.config.write_text(json.dumps(self.policy))

    @asynccontextmanager
    async def client(self, user):
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app),
                headers={"Authorization": "Bearer opaque-" + user},
            ) as http,
            streamable_http_client(
                "http://127.0.0.1:9911/v1/service-tools/mcp", http_client=http
            ) as (r, w, _),
            ClientSession(r, w) as client,
        ):
            await client.initialize()
            yield client

    async def events(self):
        async with database.async_session() as db:
            rows = list(await db.scalars(select(ServiceToolEvent)))
            for row in rows:
                self.assertTrue(verify_audit_chain(row.chain))
                for secret in ("credential-", "opaque-", "private-body"):
                    self.assertNotIn(secret, json.dumps(row.chain))
            return rows

    async def test_scoped_discovery_and_denials(self):
        async with self.app.router.lifespan_context(self.app):
            for user, names in (
                ("a", ["lookup", "submit"]),
                ("b", ["lookup"]),
                ("c", []),
            ):
                async with self.client(user) as client:
                    self.assertEqual(
                        [t.name for t in (await client.list_tools()).tools], names
                    )
                    if user != "a":
                        self.assertTrue((await client.call_tool("submit", {})).isError)
                    if user != "c":
                        self.assertFalse((await client.call_tool("lookup", {})).isError)
                    self.assertTrue(
                        (await client.call_tool("lookup", {"actor": "a"})).isError
                    )
            self.assertEqual(
                [r[0] for r in self.upstream.calls],
                [
                    {"Authorization": "Bearer credential-a"},
                    {"Authorization": "Bearer credential-b"},
                ],
            )
            self.policy["agents"]["agent"] = []
            self.save()
            async with self.client("a") as client:
                self.assertFalse((await client.list_tools()).tools)
                self.assertTrue((await client.call_tool("lookup", {})).isError)
        self.assertIn("denied", [row.outcome for row in await self.events()])

    async def test_signed_follow_is_single_use_and_never_falls_back(self):
        async with database.async_session() as db:
            db.add(
                identity.FollowIntent(
                    call_id="call-a", audience="non1", page_call="bound-page-000001"
                )
            )
            await db.commit()
        with patch.dict(
            "app.services.service_tool_gateway.gateway.ALIASES", non1="provider"
        ):
            async with (
                self.app.router.lifespan_context(self.app),
                self.client("a") as client,
            ):
                self.assertFalse((await client.call_tool("lookup", {})).isError)
                self.assertFalse(
                    (await client.call_tool("submit", {"text": "one"})).isError
                )
                self.assertTrue(
                    (await client.call_tool("submit", {"text": "two"})).isError
                )
        self.assertEqual(len(self.upstream.calls), 2)
        self.assertNotIn("X-Workbench-Page-Call", self.upstream.calls[0][0])
        self.assertEqual(
            self.upstream.calls[1][0]["X-Workbench-Page-Call"], "bound-page-000001"
        )

    async def test_oauth_gateway_proof_is_scoped_and_not_returned(self):
        proof = "ab" * 32
        path = self.root / "channel"
        path.write_text(proof)
        path.chmod(0o600)
        binding = self.policy["bindings"]["ref-a"]
        del binding["token_sha256"], binding["token_file"]
        binding["oauth"] = {
            "issuer": "https://id.invalid",
            "resource": "http://localhost:11111/mcp",
            "client_id": "public",
            "introspection_client_id": "check",
            "secret_file": str(self.root / "unused"),
            "gateway_secret_file": str(path),
            "endpoints": {},
            "callback": "https://gateway.invalid/callback",
            "return_url": "https://app.invalid",
            "subject": "a",
            "scope": "read write",
        }
        self.save()
        async with database.async_session() as db:
            db.add(
                identity.FollowIntent(
                    call_id="call-a", audience="non1", page_call="bound-page-000001"
                )
            )
            await db.commit()
        with (
            patch.dict(
                "app.services.service_tool_gateway.gateway.ALIASES", non1="provider"
            ),
            patch(
                "app.services.service_tool_gateway.policy.delegated_credential",
                return_value="delegated",
            ),
        ):
            async with (
                self.app.router.lifespan_context(self.app),
                self.client("a") as client,
            ):
                self.assertFalse((await client.call_tool("lookup", {})).isError)
                self.upstream.echo = True
                result = await client.call_tool("submit", {"text": "one"})
                self.assertTrue(result.isError)
                self.assertNotIn(proof, str(result))
        self.assertNotIn("X-Workbench-Gateway-Secret", self.upstream.calls[0][0])
        self.assertEqual(self.upstream.calls[1][0]["X-Workbench-Gateway-Secret"], proof)

    async def test_signed_follow_rejects_another_target(self):
        async with database.async_session() as db:
            db.add(
                identity.FollowIntent(
                    call_id="call-a", audience="dios", page_call="bound-page-000002"
                )
            )
            await db.commit()
        async with (
            self.app.router.lifespan_context(self.app),
            self.client("a") as client,
        ):
            self.assertTrue((await client.call_tool("submit", {})).isError)
        self.assertFalse(self.upstream.calls)

    async def test_write_race_and_unknown(self):
        async with (
            self.app.router.lifespan_context(self.app),
            self.client("a") as client,
        ):
            replies = await asyncio.gather(
                *(
                    client.call_tool("submit", {"text": "private-body"})
                    for _ in range(2)
                )
            )
            self.assertEqual(sum(r.isError for r in replies), 1)
            self.assertEqual(len(self.upstream.calls), 1)
            self.upstream.bad = True
            for _ in range(2):
                self.assertTrue((await client.call_tool("submit", {})).isError)
            self.assertEqual(len(self.upstream.calls), 2)
        self.assertCountEqual(
            [r.outcome for r in await self.events() if r.tool == "submit"],
            ["succeeded", "denied", "result_unknown", "denied"],
        )

    async def test_revoke_one_in_flight(self):
        async with (
            self.app.router.lifespan_context(self.app),
            self.client("a") as a,
            self.client("b") as b,
        ):
            pending = asyncio.create_task(a.call_tool("submit", {"text": "slow"}))
            await asyncio.wait_for(self.upstream.started.wait(), 3)
            async with database.async_session() as db:
                turn = await db.get(identity.Turn, "call-a")
                turn.stop_requested = True
                await db.commit()
            self.assertFalse((await b.call_tool("lookup", {})).isError)
            self.assertTrue((await asyncio.wait_for(pending, 3)).isError)
            self.assertTrue(self.upstream.cancelled.is_set())
        self.assertEqual(
            {r.call_id: r.outcome for r in await self.events()},
            {"call-a": "result_unknown", "call-b": "succeeded"},
        )

    async def test_direct_cancellation_and_expiry(self):
        grant = await identity.resolve_grant("opaque-a")
        pending = asyncio.create_task(
            self.gateway.dispatch("opaque-a", grant, "submit", {"text": "slow"})
        )
        await asyncio.wait_for(self.upstream.started.wait(), 3)
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.assertTrue(self.upstream.cancelled.is_set())
        self.assertEqual((await self.events())[0].outcome, "result_unknown")
        async with database.async_session() as db:
            turn = await db.get(identity.Turn, "call-a")
            turn.exp = 0
            await db.commit()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app)
        ) as client:
            for token in ["opaque-a", "unknown"]:
                reply = await client.post(
                    "http://127.0.0.1:9911/v1/service-tools/mcp",
                    headers={"Authorization": "Bearer " + token},
                )
                self.assertEqual(reply.status_code, 401)

    async def test_no_route_when_unconfigured(self):
        with patch.dict(os.environ, DIOS_SERVICE_TOOLS_FILE=""):
            app = FastAPI()
            before = list(app.routes)
            install_gateway(app)
            self.assertEqual(before, app.routes)

    async def test_binding_mismatch_and_tampering(self):
        async with (
            self.app.router.lifespan_context(self.app),
            self.client("a") as client,
        ):
            self.policy["bindings"]["ref-a"]["sub"] = "b"
            self.save()
            self.assertTrue((await client.call_tool("submit", {})).isError)
            self.policy["bindings"]["ref-a"]["sub"] = "a"
            self.save()
            (self.root / "a").write_text("rotated")
            self.assertTrue((await client.call_tool("submit", {})).isError)
            (self.root / "a").write_text("credential-a")
            path = self.root / "catalog.json"
            catalog = json.loads(path.read_text())
            catalog["tools"]["submit"]["url"] = "http://localhost:9999/mcp"
            path.write_text(json.dumps(catalog))
            self.assertTrue((await client.call_tool("submit", {})).isError)
            self.assertTrue((await client.call_tool("private-body", {})).isError)
            self.assertFalse(self.upstream.calls)
        self.assertTrue(
            all(
                e.outcome == "denied" and e.tool != "private-body"
                for e in await self.events()
            )
        )

    async def test_recheck_after_initialization_and_approval_guard(self):
        original = self.gateway.transport.open

        @asynccontextmanager
        async def rotate(registration, headers):
            async with original(registration, headers) as channel:
                (self.root / "a").write_text("replacement")
                yield channel

        async with (
            self.app.router.lifespan_context(self.app),
            self.client("a") as client,
        ):
            self.gateway.transport.open = rotate
            self.assertTrue((await client.call_tool("submit", {})).isError)
            self.assertFalse(self.upstream.calls)
            self.gateway.transport.open = original
            (self.root / "a").write_text("credential-a")
            path = self.root / "catalog.json"
            catalog = json.loads(path.read_text())
            row = catalog["tools"]["submit"]
            row["approval_required"] = True
            row["permission"]["resource_version"] = digest(
                {k: v for k, v in row.items() if k not in ("enabled", "permission")}
            )
            path.write_text(json.dumps(catalog))
            pin = digest(row["permission"])
            self.policy["bindings"]["ref-a"]["allow"] = [pin]
            self.policy["agents"]["agent"] = [pin]
            self.policy["applications"]["app"] = [pin]
            self.policy["resources"]["submit"]["permission"] = pin
            self.save()
            self.assertFalse((await client.list_tools()).tools)
            self.assertTrue((await client.call_tool("submit", {})).isError)
            self.assertFalse(self.upstream.calls)

    async def test_profile_empty_denies_discovery_and_dispatch(self):
        self.profile.config.tools = []
        async with (
            self.app.router.lifespan_context(self.app),
            self.client("a") as client,
        ):
            self.assertFalse((await client.list_tools()).tools)
            self.assertTrue((await client.call_tool("lookup", {})).isError)
            self.assertFalse(self.upstream.calls)

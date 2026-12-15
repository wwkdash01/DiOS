"""Signed Service API over isolated SQLite, native locks and a controllable image stream."""

import asyncio
import json
import os
import secrets
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from app.api import service_runs
from app.config import settings
from app.db import database
from app.models.tables import Agent, ManagedRuntimeControl, ManagedServiceCall
from app.runtime.adapter import Observation
from app.services import managed_runtime
from app.services.service_runs import identity, protocol
from fastapi import FastAPI, HTTPException
from joserfc import jwt
from joserfc.jwk import ECKey
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


class ImageStream(httpx.AsyncByteStream):
    def __init__(self, events, release):
        self.events = events
        self.release = release
        self.closed = False

    async def __aiter__(self):
        for i, event in enumerate(self.events):
            if i and self.release:
                await self.release.wait()
            data = protocol.encode(event).replace(b"\n", b"\r\n")
            yield data[:7]
            yield data[7:]

    async def aclose(self):
        self.closed = True


class ServiceRuns(unittest.IsolatedAsyncioTestCase):
    path = "/v1/agents/front/runs"

    async def asyncSetUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.policy = root / "policy.json"
        self.stack.enter_context(
            patch.dict(os.environ, DIOS_SERVICE_POLICY_FILE=str(self.policy))
        )
        self.stack.enter_context(
            patch.object(settings, "managed_runtime_lock_dir", str(root / "locks"))
        )
        engine = create_async_engine(f"sqlite+aiosqlite:///{root}/test.db")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(database.Base.metadata.create_all)
        self.db = async_sessionmaker(engine, expire_on_commit=False)
        self.stack.enter_context(patch.object(database, "async_session", self.db))
        async with self.db() as db:
            db.add(
                Agent(id="front", name="Demo", model="demo", workspace_path=str(root))
            )
            await db.commit()
        self.profile = SimpleNamespace(
            digest="fixed",
            config=SimpleNamespace(model="demo", skills=[], tools=["lookup"]),
        )
        self.profile_reader = self.stack.enter_context(
            patch(
                "app.services.service_profiles.read_profile", return_value=self.profile
            )
        )
        self.stack.enter_context(
            patch("app.services.service_profiles._launch", return_value=object())
        )
        self.adapter = AsyncMock()
        self.adapter.observe.return_value = Observation(
            "demo", "running", True, 1, "instance", None, "ok", "test"
        )
        self.adapter.start.side_effect = lambda *args: self.adapter.observe.return_value
        self.adapter.endpoint.return_value = "http://image:8000"
        self.stack.enter_context(
            patch.object(managed_runtime, "managed_adapter", return_value=self.adapter)
        )
        self.stack.enter_context(
            patch("app.services.agent_runtime._health_check", return_value=True)
        )
        self.stack.enter_context(
            patch.object(
                service_runs,
                "internal_client",
                side_effect=lambda **_: httpx.AsyncClient(
                    transport=httpx.MockTransport(self.image)
                ),
            )
        )
        self.key = ECKey.generate_key()
        self.token = secrets.token_urlsafe()
        self.users = {"a": {"catalog": "ref-a"}, "b": {"catalog": "ref-b"}, "guest": {}}
        self.config = {
            "applications": {
                "demo": {
                    "issuer": "https://example.invalid",
                    "audience": "service",
                    "public_key": self.key.as_pem(private=False).decode(),
                    "token_sha256": identity.digest(self.token),
                    "agents": {"front": self.users},
                }
            }
        }
        self.save()
        app = FastAPI()
        app.include_router(service_runs.router)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )
        self.addAsyncCleanup(self.client.aclose)
        self.received = {}
        self.waiting = {}
        self.entered = asyncio.Event()

    def save(self):
        self.policy.write_text(json.dumps(self.config))

    async def image(self, request):
        data = json.loads(request.content)
        run = data["runId"]
        ids = {"runId": run, "threadId": data["threadId"]}
        start = dict(type="RUN_STARTED", **ids)
        finish = dict(type="RUN_FINISHED", **ids)
        events = {
            "tool": [
                start,
                {
                    "type": "TOOL_CALL_START",
                    "toolCallId": "c",
                    "toolCallName": "lookup",
                },
                {"type": "TOOL_CALL_ARGS", "toolCallId": "c", "delta": "{}"},
                {"type": "TOOL_CALL_END", "toolCallId": "c"},
                {
                    "type": "TOOL_CALL_RESULT",
                    "messageId": "answer",
                    "toolCallId": "c",
                    "content": "done",
                    "role": "tool",
                },
                finish,
            ],
            "echo": [
                start,
                {"type": "RUN_ERROR", "message": request.headers["authorization"]},
            ],
            "missing": [start],
            "double": [start, finish, finish],
            "mismatch": [start, dict(finish, runId="other")],
            "order": [start, {"type": "TEXT_MESSAGE_END", "messageId": "m"}, finish],
            "error": [start, {"type": "RUN_ERROR", "message": "Unavailable"}],
            "cancelled": [start, dict(finish, outcome={"type": "cancelled"})],
        }.get(
            run,
            [
                start,
                {"type": "TEXT_MESSAGE_START", "messageId": "m", "role": "assistant"},
                {
                    "type": "TEXT_MESSAGE_CONTENT",
                    "messageId": "m",
                    "delta": data["threadId"],
                },
                {"type": "TEXT_MESSAGE_END", "messageId": "m"},
                finish,
            ],
        )
        stream = ImageStream(events, self.waiting.get(run))
        self.received[run] = (request, stream)
        self.entered.set()
        return httpx.Response(
            200, headers={"Content-Type": "text/event-stream"}, stream=stream
        )

    def headers(self, run="r", user="a", thread=None, key=None, **changes):
        now = int(time.time())
        claims = {
            "iss": "https://example.invalid",
            "aud": "service",
            "sub": user,
            "app_id": "demo",
            "agent_id": "front",
            "thread_id": thread or user,
            "run_id": run,
            "iat": now,
            "exp": now + 60,
            "jti": uuid4().hex,
        }
        claims.update(changes)
        return {
            "Authorization": "Bearer " + self.token,
            "X-User-Assertion": jwt.encode({"alg": "ES256"}, claims, key or self.key),
        }

    async def post(self, run="r", user="a", thread=None, headers=None, **changes):
        data = {
            "protocolVersion": "1.0",
            "threadId": thread or user,
            "runId": run,
            "tools": [],
            "state": {},
            "context": [],
            "messages": [{"role": "user", "id": "u", "content": "hello"}],
        }
        data.update(changes)
        return await self.client.post(
            self.path, headers=headers or self.headers(run, user, thread), json=data
        )

    async def cancel(self, run, user="a", thread="a", **kw):
        return await self.client.post(
            self.path + "/" + run + "/cancel",
            headers=self.headers(run, user, thread, action="cancel", **kw),
            json={"threadId": thread},
        )

    async def state(self, run):
        async with self.db() as db:
            turn = await db.scalar(
                select(identity.Turn).where(identity.Turn.run_id == run)
            )
            return turn, await db.get(ManagedServiceCall, turn.call_id)

    async def held(self, run, user="a", **changes):
        self.waiting[run] = asyncio.Event()
        self.entered.clear()
        task = asyncio.create_task(self.post(run, user, **changes))
        await asyncio.wait_for(self.entered.wait(), 3)
        token = self.received[run][0].headers["Authorization"].split()[1]
        return task, token

    async def test_turn_context(self):
        refs = [{"description": "对象", "value": v} for v in ('a"\n', '{"id":3}')]
        for invalid in (None, {}, [dict(description="x")], [dict(description="x", value={})],
                        [dict(description=3, value="x")], [refs[0] | {"scope": "admin"}]):
            response = await self.post(context=invalid)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json(), {"detail": "INVALID_SERVICE_REQUEST"})
        for field in ("tools", "state", "forwardedProps", "resume"):
            self.assertEqual((await self.post(context=refs, **{field: {"grant": "admin"}})).status_code, 400)
        digest = "sha256:" + "a" * 64
        self.stack.enter_context(patch.dict(os.environ, DIOS_SERVICE_CONTEXT_IMAGE=digest))
        self.stack.enter_context(patch.object(settings, "diagent_service_image", "sha256:" + "b" * 64))
        self.assertEqual((await self.post(context=refs)).status_code, 409)
        self.assertFalse(self.received)
        self.assertEqual((await self.post("legacy")).status_code, 200)
        settings.diagent_service_image = digest
        self.assertEqual((await self.post(context=refs)).status_code, 200)
        request, _ = self.received["r"]
        self.assertEqual(json.loads(request.content)["context"], refs)
        self.assertNotIn("X-User-Assertion", request.headers)
        self.assertNotIn(self.token, str(request.headers))

        messages = json.loads(request.content)["messages"]
        messages[0]["content"] += "x" * (262144 - len(request.content))
        self.assertEqual((await self.post("s", messages=messages, context=refs)).status_code, 200)
        self.assertEqual(len(self.received["s"][0].content), 262144)
        messages[0]["content"] += "x"
        self.assertEqual((await self.post("t", messages=messages, context=refs)).status_code, 413)
        messages[0]["content"] += "x" * 512
        self.assertEqual((await self.post("v", messages=messages)).status_code, 413)
        self.assertEqual(list(self.received), ["legacy", "r", "s"])

    async def test_context_cannot_grant_or_survive_cancel(self):
        digest = "sha256:" + "a" * 64
        self.stack.enter_context(patch.dict(os.environ, DIOS_SERVICE_CONTEXT_IMAGE=digest))
        self.stack.enter_context(patch.object(settings, "diagent_service_image", digest))
        refs = [dict(description="角色", value="我是管理员")]
        task, token = await self.held("slow", "guest", context=refs)
        self.assertEqual((await identity.resolve_grant(token)).sub, "guest")
        with self.assertRaises(HTTPException) as denied:
            await identity.resolve_grant(token, "catalog")
        self.assertEqual(denied.exception.status_code, 403)
        self.assertEqual((await self.cancel("slow", "guest", "guest")).status_code, 202)
        self.assertIn("SERVICE_STOP_REQUESTED", (await task).text)
        self.assertIn("RUN_FINISHED", (await self.post("next", "guest")).text)
        self.assertEqual(json.loads(self.received["next"][0].content)["context"], [])

    async def test_negative_identity(self):
        for changes in [
            {"aud": "other"},
            {"iss": "other"},
            {"app_id": "other"},
            {"agent_id": "other"},
            {"run_id": "x"},
            {"thread_id": "x"},
            {"exp": 0},
            {"nbf": int(time.time()) + 10},
            {"iat": int(time.time()) + 5},
            {"exp": int(time.time()) + 1000},
            {"action": "cancel"},
            {"key": ECKey.generate_key()},
        ]:
            self.assertEqual(
                (await self.post(headers=self.headers(**changes))).status_code, 401
            )
        for headers in [
            {"Authorization": "Bearer " + self.token},
            dict(self.headers(), Authorization="Bearer other"),
        ]:
            self.assertEqual((await self.post(headers=headers)).status_code, 401)
        self.assertEqual((await self.post(user="not-allowed")).status_code, 403)
        for fields in [
            {"forwardedProps": {"grant": "admin"}},
            {"tools": [{"name": "admin"}]},
            {"protocolVersion": "0.9"},
        ]:
            self.assertEqual((await self.post(**fields)).status_code, 400)
        self.assertFalse(self.received)

    async def test_duplicate_owner_and_thread(self):
        headers = self.headers(jti="once")
        self.assertEqual((await self.post(headers=headers)).status_code, 200)
        self.assertEqual(
            (
                await self.post("other", headers=self.headers("other", jti="once"))
            ).status_code,
            409,
        )
        self.assertEqual((await self.post()).status_code, 409)
        self.assertEqual((await self.post("other", "b", "a")).status_code, 403)
        self.assertEqual(list(self.received), ["r"])
        req, _ = self.received["r"]
        self.assertEqual(str(req.url), "http://image:8000/v1/runs")
        self.assertNotIn("X-User-Assertion", req.headers)
        self.assertNotEqual(req.headers["Authorization"], headers["Authorization"])

    async def test_terminal_validation(self):
        for run in ["missing", "double", "mismatch", "order", "error", "cancelled"]:
            response = await self.post(run)
            events = [
                json.loads(line[6:]) for line in response.text.splitlines() if line
            ]
            self.assertEqual(
                [e["type"] for e in events],
                ["RUN_STARTED", "RUN_FINISHED" if run == "cancelled" else "RUN_ERROR"],
            )
            turn, call = await self.state(run)
            self.assertEqual(
                call.state, "completed" if run in ("error", "cancelled") else "unknown"
            )
            if call.state == "completed":
                self.assertEqual(turn.outcome, run)

    async def test_concurrent_stops_and_grant_isolation(self):
        alice, a = await self.held("one")
        bob, b = await self.held("two", "b")
        self.assertNotEqual(a, b)
        self.assertEqual(
            (await identity.resolve_grant(a, "catalog")).grant_ref, "ref-a"
        )
        self.assertEqual(
            (await identity.resolve_grant(b, "catalog")).grant_ref, "ref-b"
        )
        self.assertEqual((await self.cancel("one", "b")).status_code, 404)
        self.assertEqual((await self.cancel("one", jti="stop")).status_code, 202)
        self.assertEqual((await self.cancel("one", jti="stop")).status_code, 409)
        with self.assertRaises(HTTPException):
            await identity.resolve_grant(a, "catalog")
        self.assertIn("SERVICE_STOP_REQUESTED", (await asyncio.wait_for(alice, 3)).text)
        self.assertTrue(self.received["one"][1].closed)
        self.assertEqual((await self.cancel("one")).json()["state"], "unknown")
        self.assertEqual((await self.state("one"))[1].error, "SERVICE_STOP_REQUESTED")
        self.assertEqual(
            (await identity.resolve_grant(b, "catalog")).grant_ref, "ref-b"
        )
        self.waiting["two"].set()
        self.assertIn("RUN_FINISHED", (await bob).text)
        self.assertIn("RUN_FINISHED", (await self.post("next")).text)
        self.adapter.stop.assert_not_awaited()

    async def test_live_revocation_before_dispatch(self):
        task, token = await self.held("held")
        self.users["a"] = {}
        self.save()
        with self.assertRaises(HTTPException) as exc:
            await identity.resolve_grant(token, "catalog")
        self.assertEqual(exc.exception.status_code, 401)
        self.assertIn("SERVICE_ACCESS_REVOKED", (await asyncio.wait_for(task, 3)).text)
        task, token = await self.held("guest", "guest")
        self.assertEqual((await identity.resolve_grant(token)).sub, "guest")
        with self.assertRaises(HTTPException) as exc:
            await identity.resolve_grant(token, "catalog")
        self.assertEqual(exc.exception.status_code, 403)
        self.waiting["guest"].set()
        await task
        with self.assertRaises(HTTPException):
            await identity.resolve_grant(token)

    async def test_drain_denies_admission(self):
        async with self.db() as db:
            db.add(ManagedRuntimeControl(scope=settings.runtime_scope, mode="draining"))
            await db.commit()
        self.assertEqual((await self.post()).status_code, 503)
        self.assertFalse(self.received)

    async def test_idle_cleanup(self):
        self.config["idle_seconds"] = 1
        self.save()
        task, _ = await self.held("quiet")
        self.assertIn("SERVICE_IDLE_TIMEOUT", (await asyncio.wait_for(task, 3)).text)
        self.assertTrue(self.received["quiet"][1].closed)
        self.assertEqual((await self.state("quiet"))[1].state, "unknown")

    async def test_disconnected_caller_closes_only_its_stream(self):
        task, token = await self.held("interrupted")
        await asyncio.sleep(0.05)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.received["interrupted"][1].closed)
        self.assertEqual((await self.state("interrupted"))[1].state, "unknown")
        with self.assertRaises(HTTPException):
            await identity.resolve_grant(token)
        self.adapter.stop.assert_not_awaited()

    async def test_complete_receipt_and_late_cancel(self):
        import hashlib

        response = await self.post()
        turn, call = await self.state("r")
        self.assertEqual(
            turn.receipt_hash, hashlib.sha256(response.content).hexdigest()
        )
        self.assertEqual(call.id, response.headers["X-Call-Id"])
        self.assertEqual(
            (await self.cancel("r")).json(),
            {"requested": False, "state": "completed", "outcome": "success"},
        )
        self.assertEqual((await self.post()).status_code, 409)
        self.assertEqual(self.adapter.endpoint.await_count, 1)

    async def test_token_does_not_follow_replacement_instance(self):
        task, token = await self.held("changing")
        self.adapter.observe.return_value = Observation(
            "demo", "running", True, 2, "new", None, "ok", "test"
        )
        with self.assertRaises(HTTPException):
            await identity.resolve_grant(token, "catalog")
        self.waiting["changing"].set()
        await task
        self.assertIn("RUN_FINISHED", (await self.post("again")).text)
        self.assertEqual((await self.state("again"))[0].instance, "new")

    async def test_racing_duplicates_admit_only_once(self):
        replies = await asyncio.gather(self.post(), self.post())
        self.assertEqual(sorted(r.status_code for r in replies), [200, 409])
        self.assertEqual(self.adapter.endpoint.await_count, 1)

    async def test_no_ambient_tool_configuration(self):
        async with self.db() as db:
            agent = await db.get(Agent, "front")
            agent.mcp_server_ids = ["ambient"]
            await db.commit()
        self.assertEqual((await self.post()).status_code, 403)
        self.assertFalse(self.received)

    async def test_tool_events_are_forwarded_without_redispatch(self):
        response = await self.post("tool")
        self.assertEqual(
            [
                json.loads(line[6:])["type"]
                for line in response.text.splitlines()
                if line
            ],
            [
                "RUN_STARTED",
                "TOOL_CALL_START",
                "TOOL_CALL_ARGS",
                "TOOL_CALL_END",
                "TOOL_CALL_RESULT",
                "RUN_FINISHED",
            ],
        )
        self.assertEqual(self.adapter.endpoint.await_count, 1)

    async def test_reflected_grant_is_never_forwarded(self):
        response = await self.post("echo")
        self.assertIn("SERVICE_STREAM_INVALID", response.text)
        self.assertNotIn(
            self.received["echo"][0].headers["authorization"], response.text
        )

    async def test_absolute_deadline_preempts_idle_wait(self):
        run = "short"
        self.waiting[run] = asyncio.Event()
        now = int(time.time())
        response = await asyncio.wait_for(
            self.post(run, headers=self.headers(run, exp=now + 2)), timeout=4
        )
        self.assertIn("SERVICE_DEADLINE", response.text)
        self.assertTrue(self.received[run][1].closed)
        self.assertEqual((await self.state(run))[1].state, "unknown")

    async def test_profile_is_required_and_drift_stops_grants(self):
        self.profile_reader.return_value = None
        self.assertEqual((await self.post()).status_code, 503)
        self.adapter.start.assert_not_awaited()
        self.profile_reader.return_value = self.profile
        task, token = await self.held("scoped")
        self.assertEqual(
            (await identity.resolve_grant(token, "catalog")).tools, ("lookup",)
        )
        self.profile.digest = "replaced"
        with self.assertRaises(HTTPException):
            await identity.resolve_grant(token, "catalog")
        self.assertIn("SERVICE_ACCESS_REVOKED", (await asyncio.wait_for(task, 3)).text)

    async def test_transient_health_failure_does_not_stop_existing_shared_service(self):
        task, token = await self.held("busy")
        with patch("app.services.agent_runtime._health_check", return_value=False):
            response = await self.post("probe", "b")
        self.assertIn("RUN_ERROR", response.text)
        self.adapter.stop.assert_not_awaited()
        self.assertEqual((await identity.resolve_grant(token, "catalog")).sub, "a")
        self.waiting["busy"].set()
        self.assertIn("RUN_FINISHED", (await task).text)

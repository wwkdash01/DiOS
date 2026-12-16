"""In-process HTTP MCP, browser and real principal/target DB with fake IdP."""

import base64
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs

import httpx
import test_agent_targets as fixtures
from app.api.os import platform_access
from app.runtime.oauth_source import OAuthSource

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "adapters/platform-mcp/src")
)
BASE = "/api/os/runtime/access"
MCP = "/api/os/runtime/mcp"
ORIGIN = "https://test"


def running(test):
    async def run(self):
        async with self.f.app.router.lifespan_context(self.f.app):
            await test(self)

    return run


class Access(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.AgentTargets.asyncSetUp(self)
        rid = self.rid = (await self.f.submit_as("a"))["id"]
        secret = self.root / "secret"
        secret.write_text("temporary")
        secret.chmod(0o600)
        provider = {
            "issuer": "https://idp",
            "endpoint": "https://idp/check",
            "client_secret_file": str(secret),
        }
        resource = ORIGIN + "/dios" + MCP
        gateway = self.root / "gateway"
        gateway.write_text("x" * 32)
        gateway.chmod(0o600)
        config = {
            "gateway_secret_file": str(gateway),
            "login_client_id": "browser",
            "web": dict(provider, audience="browser", client_id="api"),
            "mcp": dict(provider, audience=resource, client_id=resource),
            "clients": ["direct"],
            "people": {
                "a": {"subject": "alice", "runs": [rid], "targets": {"target": True}},
                "b": {"subject": "bob", "targets": {"target": False}},
                "c": {"subject": "admin", "manage": True},
            },
        }
        path = self.root / "access.json"
        path.write_text(json.dumps(config))
        self.enterContext(patch.dict(os.environ, DIOS_PLATFORM_ACCESS_FILE=str(path)))
        self.revoked = False

        def introspect(request):
            token = parse_qs(request.content.decode())["token"][0]
            if token == "down":
                return httpx.Response(503)
            web = token.startswith("web-")
            if web:
                self.assertEqual(
                    base64.b64decode(request.headers["authorization"][6:]),
                    b"api:temporary",
                )
            if token.startswith("web-down"):
                return httpx.Response(200, json={"active": True})
            return httpx.Response(
                200,
                json={
                    "active": not self.revoked,
                    "iss": "https://idp",
                    "exp": time.time() + (-1 if token.startswith("expired") else 60),
                    "sub": token.split("-")[-1],
                    "aud": [resource, "other"]
                    if token.startswith("multi")
                    else "browser"
                    if web or token.startswith("wrong")
                    else resource,
                    "client_id": "api"
                    if token.startswith("web-api")
                    else "browser"
                    if web
                    else "other"
                    if token.startswith("client")
                    else "direct",
                    "scope": "dios.console"
                    if web and not token.startswith("web-read")
                    else "none"
                    if token.startswith("scope")
                    else "dios.read"
                    if token.startswith("read")
                    else "dios.read dios.configure",
                },
            )

        self.enterContext(
            patch(
                "app.services.platform_access.OAuthSource",
                lambda cfg: OAuthSource(cfg, transport=httpx.MockTransport(introspect)),
            )
        )
        platform_access.install(self.f.app)

    save = fixtures.AgentTargets.save
    request = fixtures.AgentTargets.request
    body = fixtures.AgentTargets.body

    async def web(self, path, who="alice", method="GET", body=None):
        return await self.f.client.request(
            method,
            BASE + path,
            json=body,
            headers={"Authorization": "Bearer web-" + who, "Origin": ORIGIN},
        )

    async def call(self, token="alice", name="dios_get_run", args=None, **headers):
        return await self.f.client.post(
            MCP,
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/json, text/event-stream",
                **headers,
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": name,
                    "arguments": args if args is not None else {"run_id": self.rid},
                },
            },
        )

    @running
    async def test_console_source(self):
        for who, status in [
            ("alice", 200),
            ("read-alice", 403),
            ("api-alice", 401),
            ("down-alice", 503),
            ("alice", 200),
        ]:
            self.assertEqual((await self.web("/runs", who)).status_code, status)
        self.revoked = True
        self.assertEqual((await self.web("/runs")).status_code, 403)

    @running
    async def test_discovery_and_authority(self):
        challenge = await self.f.client.get(MCP)
        self.assertEqual(challenge.status_code, 401)
        path = "/.well-known/oauth-protected-resource/dios" + MCP
        self.assertIn(ORIGIN + path, challenge.headers["www-authenticate"])
        self.assertEqual(
            (await self.f.client.get(path)).json()["resource"], ORIGIN + "/dios" + MCP
        )
        for token, status in [
            ("wrong-alice", 401),
            ("multi-alice", 401),
            ("expired-alice", 401),
            ("client-alice", 401),
            ("nobody", 403),
            ("scope-alice", 403),
            ("down", 503),
        ]:
            self.assertEqual((await self.call(token)).status_code, status)
        actual = (await self.call()).json()["result"]["structuredContent"]
        self.assertEqual(actual, (await self.web("/runs/" + self.rid)).json())
        self.assertEqual((await self.web("/runs", "bob")).json()["items"], [])
        self.assertTrue((await self.call("bob")).json()["result"]["isError"])
        self.revoked = True
        self.assertEqual((await self.call()).status_code, 401)

    @running
    async def test_restrict_and_configure(self):
        self.assertEqual((await self.web("/grants")).status_code, 403)
        self.assertEqual((await self.web("/targets/target", "admin")).status_code, 403)
        body = await self.body()
        args = dict(agent_id="target", **body)
        for token in ["read-alice", "bob"]:
            self.assertTrue(
                (await self.call(token, "dios_configure_agent", args)).json()["result"][
                    "isError"
                ]
            )
        self.assertEqual(await self.body(), body)
        grant = (await self.web("/grants", "admin")).json()["items"][0]
        edit = {"version": grant["version"], "permissions": {"runs": [], "targets": {}}}
        self.assertEqual(
            (await self.web("/grants/a", "admin", "PUT", edit)).status_code, 200
        )
        self.assertEqual(
            (await self.web("/grants/a", "admin", "PUT", edit)).status_code, 409
        )
        self.assertEqual((await self.web("/targets/target")).status_code, 403)
        self.assertTrue((await self.call()).json()["result"]["isError"])
        self.assertEqual(
            (
                await self.web(
                    "/grants/a",
                    "admin",
                    "PUT",
                    {"version": 1, "permissions": grant["permissions"]},
                )
            ).status_code,
            200,
        )
        result = (await self.call("alice", "dios_configure_agent", args)).json()[
            "result"
        ]
        self.assertTrue(result["structuredContent"]["configured"])
        self.assertEqual(
            (await self.web("/targets/target", method="POST", body=body)).status_code,
            409,
        )

    @running
    async def test_public_client_cannot_follow(self):
        body = await self.body()
        args = dict(agent_id="target", **body)
        headers = {"X-Workbench-Page-Call": "public_client_12345"}
        for extra in ({}, {"X-Workbench-Gateway-Secret": "y" * 32}):
            response = await self.call(
                "alice", "dios_configure_agent", args, **headers, **extra
            )
            self.assertEqual(response.status_code, 403)
        self.assertEqual(await self.body(), body)

    @running
    async def test_follow_and_replay(self):
        import asyncio
        from types import SimpleNamespace

        from app.services import platform_follow as follow

        body = await self.body()
        args = dict(agent_id="target", **body)
        call = "test_workbench_page_1"
        headers = {
            "X-Workbench-Page-Call": call,
            "X-Workbench-Gateway-Secret": "x" * 32,
        }

        async def invoke():
            return (
                await self.call("alice", "dios_configure_agent", args, **headers)
            ).json()["result"]

        task = asyncio.create_task(invoke())
        async with asyncio.timeout(3):
            while not follow.pending:
                await asyncio.sleep(0.01)
        from app.services.platform_access import directory, limits

        ref, _, _ = await limits(directory(), "a")
        user = SimpleNamespace(snapshot=(None, ref))
        async with follow.claim(user, call, "target") as intent:
            async with follow.claim(user, call, "target") as duplicate:
                self.assertIsNone(duplicate)
            path = "/targets/target/follow/" + call
            data = {"nonce": intent["nonce"], "values": body}
            self.assertEqual(
                (await self.web(path, "bob", "POST", data)).status_code, 403
            )
            self.assertEqual(
                (await self.web(path, "alice", "POST", data)).status_code, 200
            )
            result = await task
            self.assertTrue(result["structuredContent"]["configured"], result)
            self.assertEqual(
                (await self.web(path, "alice", "POST", data)).status_code, 409
            )
        self.assertEqual(await invoke(), result)
        self.assertFalse(follow.pending)

    @running
    async def test_no_fallback(self):
        from app.services import platform_follow as follow

        body = await self.body()
        with patch.object(follow, "DEADLINE", 0.02):
            for call in ["bad", "valid_but_no_page"]:
                result = await self.call(
                    "alice",
                    "dios_configure_agent",
                    dict(agent_id="target", **body),
                    **{
                        "X-Workbench-Page-Call": call,
                        "X-Workbench-Gateway-Secret": "x" * 32,
                    },
                )
                self.assertTrue(result.json()["result"]["isError"])
        self.assertEqual(await self.body(), body)

    @running
    async def test_disconnect_cancel_mismatch_and_live_revocation(self):
        import asyncio
        from types import SimpleNamespace

        from app.services import platform_follow as follow
        from app.services.platform_access import directory, limits

        body = await self.body()
        ref, _, _ = await limits(directory(), "a")
        user = SimpleNamespace(snapshot=(None, ref))
        for case in ("disconnect", "cancel", "mismatch", "revoke"):
            call = "page_workbench_" + case
            task = asyncio.create_task(
                self.call(
                    "alice",
                    "dios_configure_agent",
                    dict(agent_id="target", **body),
                    **{
                        "X-Workbench-Page-Call": call,
                        "X-Workbench-Gateway-Secret": "x" * 32,
                    },
                )
            )
            async with asyncio.timeout(3):
                while not follow.pending:
                    await asyncio.sleep(0.01)
            async with follow.claim(user, call, "target") as intent:
                if case != "disconnect":
                    values = None if case == "cancel" else body
                    if case == "mismatch":
                        values = dict(body, profile_digest="1" * 64)
                    if case == "revoke":
                        self.grant["configure"] = False
                        self.save()
                    ack = await self.web(
                        "/targets/target/follow/" + call,
                        "alice",
                        "POST",
                        {"nonce": intent["nonce"], "values": values},
                    )
                    self.assertEqual(ack.status_code, 200 if case == "revoke" else 409)
                    self.assertTrue((await task).json()["result"]["isError"])
            self.assertTrue((await task).json()["result"]["isError"])
            self.grant["configure"] = True
            self.save()
            self.assertEqual(await self.body(), body)

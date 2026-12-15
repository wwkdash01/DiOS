import asyncio
import hashlib
import json
import tempfile
import threading
import time
import unittest
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from dios_platform_mcp.server import create_app
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def digest(data):
    return hashlib.sha256(data).hexdigest()


class PlatformTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.auth = self.dir / "upstream"
        self.auth.write_text("runtime-test-only")
        self.principal = dict(
            issuer="local",
            audience="dios-runtime",
            scope="demo",
            id="p1",
            actor="app",
            subject="member",
            revision=1,
        )
        self.binding = dict(
            principal=self.principal.copy(),
            enabled=True,
            expires_at=time.time() + 60,
            token_sha256=digest(b"front-test-only"),
            upstream_token_file=str(self.auth),
            upstream_token_sha256=digest(self.auth.read_bytes()),
        )
        self.config = self.dir / "config"
        self.actions = ["run.read", "run.submit"]
        self.mode = "principal"
        self.hook = lambda: None
        self.requests = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.headers["Authorization"] != "Bearer runtime-test-only":
                    self.send_error(401)
                    return
                status, data = owner.respond(self.path)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

        self.runtime = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(
            target=self.runtime.serve_forever, args=(0.01,), daemon=True
        )
        worker.start()
        self.addCleanup(self.runtime.server_close)
        self.addCleanup(worker.join)
        self.addAsyncCleanup(asyncio.to_thread, self.runtime.shutdown)
        self.save()
        self.app = create_app(self.config)
        self.validator = Draft202012Validator(
            json.loads((Path(__file__).parents[1] / "result.schema.json").read_text())
        )

    def save(self):
        self.config.write_text(
            json.dumps(
                dict(
                    version=1,
                    audience="dios-platform",
                    bindings=[self.binding],
                    upstream_url=f"http://127.0.0.1:{self.runtime.server_port}",
                )
            )
        )

    def respond(self, url):
        self.requests.append(url)
        parsed = urlsplit(url)
        path = parsed.path.removeprefix("/api/os/runtime")
        params = parse_qs(parsed.query)
        if path == "/identity":
            return 200, dict(
                mode=self.mode, principal=self.principal, profiles={"p": self.actions}
            )
        self.hook()
        if path == "/profiles":
            return 200, dict(
                items=[
                    dict(
                        id="p",
                        deployment_id="d",
                        revision_ref="rev",
                        deployment_state="ready",
                        input_ids=["item"],
                        profile_digest="a" * 64,
                        secret="private",
                    ),
                    dict(id="hidden"),
                ]
            )
        run = dict(
            id="r",
            state="succeeded",
            version=4,
            profile_id="p",
            access=self.actions,
            diagnostics="private",
            attempts=[{"output_excerpt": "private"}],
        )
        if path == "/runs":
            if params.get("cursor") == ["bad"]:
                return 400, dict(detail="INVALID_CURSOR")
            return 200, dict(items=[run], next_cursor="next")
        if path == "/runs/r":
            return 200, run
        if path == "/runs/r/evidence":
            section = params["section"][0]
            allowed = section != "tools" or "tool.read" in self.actions
            row = dict(id="row", attempt_id="a", session="private", output="private")
            if section == "tools":
                row.update(
                    tool_id="tool-a",
                    receipt_recorded=True,
                    arguments={"token": "private"},
                )
            return 200, dict(
                schema_version=1,
                section=section,
                access="granted" if allowed else "restricted",
                root=dict(
                    run,
                    execution=dict(
                        deployment_id="d",
                        revision_ref="rev",
                        dependencies={"tools": ["private"]},
                    ),
                ),
                items=[row],
                next_cursor="more",
            )
        return 404, dict(detail="NOT_FOUND")

    @asynccontextmanager
    async def session(self):
        async with self.app.router.lifespan_context(self.app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app),
                headers={"Authorization": "Bearer front-test-only"},
            ) as http:
                async with streamable_http_client(
                    "http://127.0.0.1:13189/mcp", http_client=http
                ) as (r, w, _):
                    async with ClientSession(r, w) as client:
                        await client.initialize()
                        self.client = client
                        yield client

    async def call(self, name, values=None, error=None):
        response = await self.client.call_tool("dios_" + name, values or {})
        self.validator.validate(response.model_dump(by_alias=True, exclude_none=True))
        raw = response.content[0].text
        for secret in ("private", "test-only", "hidden"):
            self.assertNotIn(secret, raw)
        data = json.loads(raw)
        self.assertEqual(response.isError, bool(error), raw)
        self.assertEqual(response.structuredContent, None if error else data)
        if error:
            self.assertEqual(data["error"], error)
        return data

    async def test_visible_views_and_pagination(self):
        async with self.session() as client:
            tools = (await client.list_tools()).tools
            self.assertEqual(len(tools), 6)
            self.assertTrue(all(t.annotations.readOnlyHint for t in tools))
            self.assertEqual(
                (await self.call("list_resources"))["items"][0]["input_ids"], ["item"]
            )
            self.assertEqual(
                (await self.call("list_deployments"))["items"][0]["revision_ref"], "rev"
            )
            self.assertEqual(
                (await self.call("list_runs", dict(limit=1, cursor="next")))[
                    "next_cursor"
                ],
                "next",
            )
            self.assertIn("/api/os/runtime/runs?limit=1&cursor=next", self.requests)
            await self.call("list_runs", dict(cursor="bad"), "INVALID_CURSOR")
            await self.call("get_run", dict(run_id="other"), "NOT_FOUND")
            self.assertEqual(
                (await self.call("get_run", dict(run_id="r")))["state"], "succeeded"
            )
            page = await self.call(
                "get_evidence",
                dict(run_id="r", section="attempts", limit=1, cursor="next"),
            )
            self.assertEqual(page["next_cursor"], "more")
            self.assertIn(
                "/api/os/runtime/runs/r/evidence?section=attempts&limit=1&cursor=next",
                self.requests,
            )
            for name, params in [
                ("list_receipts", {}),
                ("get_evidence", {"section": "tools"}),
            ]:
                result = await self.call(name, dict(run_id="r", **params))
                self.assertEqual(
                    (result["access"], result["items"], result["next_cursor"]),
                    ("restricted", [], None),
                )
            self.actions.append("tool.read")
            result = await self.call("list_receipts", dict(run_id="r"))
            self.assertTrue(result["items"][0]["receipt_recorded"])
            self.assertFalse(any("/deployments" in url for url in self.requests))

    async def test_invalid_inputs_and_identity(self):
        async with self.session():
            for args in (
                {"token": "test-only"},
                {"url": "http://localhost"},
                {"principal": "p"},
                {"limit": 101},
            ):
                await self.call("list_runs", args, "INVALID_ARGUMENTS")
            await self.call("get_run", {"run_id": "../secret"}, "INVALID_ARGUMENTS")
            self.assertFalse(self.requests)
            self.mode = "operator"
            await self.call("list_runs", error="IDENTITY_CHANGED")
            self.mode = "principal"
            self.principal["revision"] = 2
            await self.call("list_runs", error="IDENTITY_CHANGED")
            self.assertTrue(all(p.endswith("/identity") for p in self.requests))

    async def test_revocation(self):
        async with self.session():
            self.hook = lambda: self.actions.remove("run.read")
            await self.call("list_runs", error="PERMISSIONS_CHANGED")
            self.actions.append("run.read")

            def revoke():
                self.binding["enabled"] = False
                self.save()

            self.hook = revoke
            await self.call("list_runs", error="UPSTREAM_UNCONFIRMED")

    async def test_no_access_and_bad_credential(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app)
        ) as http:
            url = "http://localhost:13189/mcp"
            for headers in ({}, {"Authorization": "Bearer unknown"}):
                self.assertEqual(
                    (await http.post(url, headers=headers)).status_code, 401
                )
            self.auth.write_text("rotated")
            self.assertEqual(
                (
                    await http.post(
                        url, headers={"Authorization": "Bearer front-test-only"}
                    )
                ).status_code,
                401,
            )
            self.assertFalse(self.requests)

    async def test_controls_explicit_and_closed(self):
        async with self.session() as client:
            await self.call("list_agent_targets", error="CONTROL_NOT_GRANTED")
            self.binding["controls"] = [
                "dios_configure_agent",
                "dios_list_agent_targets",
                "dios_cancel_task",
            ]
            self.save()
            tools = {t.name: t for t in (await client.list_tools()).tools}
            self.assertEqual(len(tools), 9)
            self.assertTrue(tools["dios_list_agent_targets"].annotations.readOnlyHint)
            self.assertFalse(tools["dios_configure_agent"].annotations.readOnlyHint)
            self.assertFalse(tools["dios_cancel_task"].annotations.readOnlyHint)
            change = dict(
                agent_id="target", profile_digest="a" * 64, expected_version="b" * 64
            )
            for key in ["actor", "model", "skills", "tools", "url", "env", "token"]:
                await self.call(
                    "configure_agent",
                    dict(change, **{key: "test-only"}),
                    "INVALID_ARGUMENTS",
                )
            self.binding["controls"] = []
            self.save()
            await self.call("configure_agent", change, "CONTROL_NOT_GRANTED")
            self.assertFalse(self.requests)

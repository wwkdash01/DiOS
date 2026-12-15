"""Optional local integration with repository runtime fixtures and MCP transport."""

import asyncio
import json
import secrets
import socket
import time
import unittest
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path

import test_runtime_principals as fixtures
import uvicorn
from app.runtime.mcp_tool_transport import McpHttpTransport
from dios_platform_mcp.server import create_app
from jsonschema import Draft202012Validator


@asynccontextmanager
async def serve(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(app, access_log=False, log_level="error")
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("server unavailable")
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            await task


class Integration(unittest.IsolatedAsyncioTestCase):
    async def test_object_grant_and_revocation(self):
        fixture = fixtures.PrincipalTests()
        await fixture.asyncSetUp()
        self.addAsyncCleanup(fixture.asyncTearDown)
        run = await fixture.submit_as("a")
        await fixture.finish()
        config = fixture.root / "adapter.json"
        credential = fixture.root / "principal-b"
        credential.write_text(fixture.tokens["b"])
        token = secrets.token_urlsafe(32)
        principal = (await fixture.get("b", "identity")).json()["principal"]
        schema = json.loads(
            (Path(__file__).parents[1] / "result.schema.json").read_text()
        )
        async with serve(fixture.app) as runtime, serve(create_app(config)) as endpoint:
            config.write_text(
                json.dumps(
                    dict(
                        version=1,
                        audience="dios-platform",
                        upstream_url=runtime,
                        bindings=[
                            dict(
                                enabled=True,
                                expires_at=time.time() + 60,
                                principal=principal,
                                token_sha256=sha256(token.encode()).hexdigest(),
                                upstream_token_file=str(credential),
                                upstream_token_sha256=sha256(
                                    credential.read_bytes()
                                ).hexdigest(),
                            )
                        ],
                    )
                )
            )

            async def call(name, **args):
                async with McpHttpTransport().open(
                    {"url": endpoint + "/mcp"}, {"Authorization": "Bearer " + token}
                ) as channel:
                    response = await channel.call(name, args, "call-1")
                Draft202012Validator(schema).validate(response)
                self.assertNotIn(token, json.dumps(response))
                self.assertNotIn(fixture.tokens["b"], json.dumps(response))
                data = json.loads(response["content"][0]["text"])
                print(json.dumps(dict(tool=name, arguments=args, result=data)))
                return data

            self.assertEqual(
                (await call("dios_list_resources"))["items"][0]["id"], "review"
            )
            self.assertEqual((await call("dios_list_deployments"))["items"], [])
            self.assertEqual((await call("dios_list_runs"))["items"], [])
            self.assertEqual(
                (await call("dios_get_run", run_id=run["id"]))["status"], 404
            )
            grants = fixture.directory["principals"]["b"]["objects"]
            grants[run["id"]] = ["run.read"]
            fixture.save()
            self.assertEqual(
                (await call("dios_get_run", run_id=run["id"]))["id"], run["id"]
            )
            for name, extra in [
                ("dios_list_receipts", {}),
                ("dios_get_evidence", {"section": "artifacts"}),
            ]:
                result = await call(name, run_id=run["id"], **extra)
                self.assertEqual(result["access"], "restricted")
                self.assertEqual(result["items"], [])
            grants[run["id"]].extend(["tool.read", "artifact.read"])
            fixture.save()
            self.assertEqual(
                (await call("dios_list_receipts", run_id=run["id"]))["access"],
                "granted",
            )
            self.assertTrue(
                (
                    await call(
                        "dios_get_evidence", run_id=run["id"], section="artifacts"
                    )
                )["items"]
            )
            grants.clear()
            fixture.save()
            self.assertEqual(
                (await call("dios_list_receipts", run_id=run["id"]))["status"], 404
            )


if __name__ == "__main__":
    unittest.main()

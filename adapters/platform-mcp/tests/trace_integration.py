"""Run a real local MCP query against Runtime with an object-level grant."""

import json
import secrets
import time
import unittest
from hashlib import sha256

import test_runtime_principals as fixtures
from app.runtime.mcp_tool_transport import McpHttpTransport
from dios_platform_mcp.server import create_app
from dios_platform_mcp.traces import NAME
from runtime_integration import serve


class TraceIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_authorized_projection_and_revocation(self):
        f = fixtures.PrincipalTests()
        await f.asyncSetUp()
        self.addAsyncCleanup(f.asyncTearDown)
        run = (await f.submit_as("a"))["id"]
        await f.finish()
        config = f.root / "adapter.json"
        auth = f.root / "principal"
        auth.write_text(f.tokens["b"])
        token = secrets.token_urlsafe(32)
        principal = (await f.get("b", "identity")).json()["principal"]
        async with serve(f.app) as runtime, serve(create_app(config)) as endpoint:
            config.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "audience": "dios-platform",
                        "upstream_url": runtime,
                        "bindings": [
                            {
                                "enabled": True,
                                "expires_at": time.time() + 60,
                                "principal": principal,
                                "controls": [NAME],
                                "token_sha256": sha256(token.encode()).hexdigest(),
                                "upstream_token_file": str(auth),
                                "upstream_token_sha256": sha256(
                                    auth.read_bytes()
                                ).hexdigest(),
                            }
                        ],
                    }
                )
            )

            async def call():
                async with McpHttpTransport().open(
                    {"url": endpoint + "/mcp"}, {"Authorization": "Bearer " + token}
                ) as channel:
                    result = await channel.call(NAME, {"run_id": run}, "trace")
                raw = result["content"][0]["text"]
                for hidden in (
                    token,
                    f.tokens["b"],
                    "session_id",
                    "output_excerpt",
                    "goal",
                    "arguments",
                ):
                    self.assertNotIn(hidden, raw)
                return json.loads(raw)

            before = await call()
            self.assertEqual(before["status"], 404)
            grants = f.directory["principals"]["b"]["objects"]
            grants[run] = ["run.read"]
            f.save()
            data = await call()
            self.assertIn("waiting_model", [s["phase"] for s in data["spans"]])
            self.assertIn("model", data["unknown"])
            grants.clear()
            f.save()
            after = await call()
            self.assertEqual(after["status"], 404)
            if __name__ == "__main__":
                print(
                    json.dumps(
                        {"before": before, "granted": data, "revoked": after}, indent=2
                    )
                )


if __name__ == "__main__":
    unittest.main()

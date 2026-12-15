"""Public Runtime routes and MCP over loopback. No operator or runner credential at the adapter."""

import json
import secrets
import time
import unittest
from hashlib import sha256
from pathlib import Path

import test_image_admission as admission
import test_runtime_principals as principals
from app.runtime.mcp_tool_transport import McpHttpTransport
from dios_platform_mcp.images import NAME
from dios_platform_mcp.server import create_app
from jsonschema import Draft202012Validator
from runtime_integration import serve


class ImageIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_public_admissions_filter_and_revocation(self):
        f = admission.AdmissionTests()
        await f.asyncSetUp()
        self.addCleanup(f.doCleanups)
        self.addAsyncCleanup(f.asyncTearDown)
        p = principals.PrincipalTests()
        await p.asyncSetUp()
        self.addAsyncCleanup(p.asyncTearDown)
        f.console.policy = p.policy
        grants = p.directory["principals"]["a"]["profiles"]["review"]["actions"]
        grants[:] = ["run.read"]
        p.save()
        token = secrets.token_urlsafe(32)
        auth = f.root / "principal"
        auth.write_text(p.tokens["a"])
        config = f.root / "adapter.json"
        principal = (await p.get("a", "identity")).json()["principal"]
        schema = json.loads(
            (Path(__file__).parents[1] / "result.schema.json").read_text()
        )
        async with serve(f.app) as runtime, serve(create_app(config)) as endpoint:
            config.write_text(
                json.dumps(
                    dict(
                        version=1,
                        audience="dios-platform",
                        upstream_url=runtime,
                        bindings=[
                            dict(
                                enabled=True,
                                expires_at=time.time() + 120,
                                principal=principal,
                                controls=[NAME],
                                token_sha256=sha256(token.encode()).hexdigest(),
                                upstream_token_file=str(auth),
                                upstream_token_sha256=sha256(
                                    auth.read_bytes()
                                ).hexdigest(),
                            )
                        ],
                    )
                )
            )

            async def call(stage):
                async with McpHttpTransport().open(
                    {"url": endpoint + "/mcp"}, {"Authorization": "Bearer " + token}
                ) as channel:
                    response = await channel.call(NAME, dict(limit=1), "query")
                Draft202012Validator(schema).validate(response)
                for secret in [
                    token,
                    p.tokens["a"],
                    f.machine,
                    "cases",
                    "signed",
                    "challenge",
                    "runner_public_key",
                    "evidence",
                ]:
                    self.assertNotIn(secret, json.dumps(response))
                data = json.loads(response["content"][0]["text"])
                self.assertFalse(response["isError"], data)
                Draft202012Validator(
                    json.loads(
                        (
                            Path(__file__).parents[1] / "approved-images.schema.json"
                        ).read_text()
                    )
                ).validate(data)
                print(
                    json.dumps(
                        dict(
                            stage=stage,
                            count=len(data["items"]),
                            observations=[
                                {
                                    k: x[k]
                                    for k in (
                                        "version",
                                        "state",
                                        "activation",
                                        "deployment_observation",
                                    )
                                }
                                for x in data["items"]
                            ],
                        )
                    )
                )
                return data["items"]

            self.assertEqual(await call("available"), [])
            job = await f.queue()
            self.assertEqual(await call("running"), [])
            await f.manager.finish("demo", f.sign(job))
            (item,) = await call("passed")
            self.assertEqual(item["image"], job["image"])
            self.assertEqual(
                item["deployment_observation"]["reason"], "DEPLOYMENT_NOT_VISIBLE"
            )
            self.assertEqual(item["activation"], "separate_approval_required")
            grants.append("run.submit")
            p.save()
            (item,) = await call("no_deployment")
            self.assertEqual(
                item["deployment_observation"]["reason"],
                "NO_VISIBLE_DEPLOYMENT_BINDING",
            )
            grants.remove("run.read")
            p.save()
            self.assertEqual(await call("no_read"), [])
            grants.append("run.read")
            p.save()
            await f.manager.command("demo", "revoke", item["version"], "test")
            self.assertEqual(await call("revoked"), [])

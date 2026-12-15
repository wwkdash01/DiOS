"""Real MCP transport, service profile and principal-specific Task control."""

import hashlib
import json
import secrets
import time
import unittest
from pathlib import Path

import test_agent_targets as fixtures
from app.runtime.mcp_tool_transport import McpHttpTransport
from dios_platform_mcp.controls import NAMES
from dios_platform_mcp.server import create_app
from jsonschema import Draft202012Validator
from runtime_integration import serve


class ControlIntegration(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.AgentTargets.asyncSetUp
    save = fixtures.AgentTargets.save

    async def test_opt_in_controls(self):
        db = self.f
        owner = await db.submit_as("a")
        run_id = owner["id"]
        config = self.root / "adapter.json"
        bindings = []
        tokens = {}
        for user in ("a", "b"):
            credential = self.root / ("principal-" + user)
            credential.write_text(db.tokens[user])
            tokens[user] = secrets.token_urlsafe(32)
            bindings.append(
                dict(
                    enabled=True,
                    expires_at=time.time() + 90,
                    principal=(await db.get(user, "identity")).json()["principal"],
                    token_sha256=hashlib.sha256(tokens[user].encode()).hexdigest(),
                    upstream_token_file=str(credential),
                    upstream_token_sha256=hashlib.sha256(
                        credential.read_bytes()
                    ).hexdigest(),
                )
            )
        schema = json.loads(
            (Path(__file__).parents[1] / "result.schema.json").read_text()
        )
        async with serve(db.app) as runtime, serve(create_app(config)) as endpoint:

            def save():
                config.write_text(
                    json.dumps(
                        dict(
                            version=1,
                            audience="dios-platform",
                            upstream_url=runtime,
                            bindings=bindings,
                        )
                    )
                )

            save()

            async def call(user, name, error=False, **args):
                async with McpHttpTransport().open(
                    {"url": endpoint + "/mcp"},
                    {"Authorization": "Bearer " + tokens[user]},
                ) as channel:
                    response = await channel.call(name, args, "operation")
                Draft202012Validator(schema).validate(response)
                raw = response["content"][0]["text"]
                for secret in [
                    *tokens.values(),
                    *db.tokens.values(),
                    "private",
                    "model/test",
                ]:
                    self.assertNotIn(secret, raw)
                self.assertEqual(response["isError"], error, raw)
                result = json.loads(raw)
                print(
                    json.dumps(
                        dict(user=user, tool=name, arguments=args, result=result)
                    )
                )
                return result

            disabled = await call("a", "dios_list_agent_targets", True)
            self.assertEqual(disabled["error"], "CONTROL_NOT_GRANTED")
            for row in bindings:
                row["controls"] = sorted(NAMES)
            save()
            self.assertEqual((await call("b", "dios_list_agent_targets"))["items"], [])
            self.assertEqual(
                len((await call("a", "dios_list_agent_targets"))["items"]), 1
            )
            target = await call("a", "dios_get_agent_target", agent_id="target")
            change = dict(
                agent_id="target",
                expected_version=target["version"],
                profile_digest=target["profile_digest"],
            )
            await call("b", "dios_configure_agent", True, **change)
            await call(
                "a", "dios_configure_agent", True, **dict(change, agent_id="front")
            )
            await call("a", "dios_configure_agent", True, **dict(change, env={}))
            self.assertTrue(
                (await call("a", "dios_configure_agent", **change))["configured"]
            )
            conflict = await call("a", "dios_configure_agent", True, **change)
            self.assertEqual(conflict["error"], "VERSION_CONFLICT")
            task = await call("a", "dios_get_run", run_id=run_id)
            cancel = dict(run_id=run_id, expected_version=task["version"])
            await call("b", "dios_cancel_task", True, **cancel)
            db.directory["principals"]["b"]["objects"][run_id] = ["run.read"]
            db.save()
            await call("b", "dios_cancel_task", True, **cancel)
            await call(
                "a",
                "dios_cancel_task",
                True,
                **dict(cancel, expected_version=task["version"] + 1),
            )
            self.assertEqual(
                (await call("a", "dios_get_run", run_id=run_id))["state"], "queued"
            )
            result = await call("a", "dios_cancel_task", **cancel)
            self.assertEqual(result["state"], "cancelled")
            self.assertEqual(
                (await call("a", "dios_get_run", run_id=run_id))["state"], "cancelled"
            )
            active = await db.submit_as("a", key="inflight")
            await db.console.store.register_worker("worker", "instance", "host", 123)
            await db.console.store.claim("worker", "instance")
            current = await call("a", "dios_get_run", run_id=active["id"])
            reply = await call(
                "a",
                "dios_cancel_task",
                run_id=active["id"],
                expected_version=current["version"],
            )
            self.assertTrue(reply["cancel_requested"])
            self.assertNotEqual(reply["state"], "cancelled")


if __name__ == "__main__":
    unittest.main()

"""Independent MCP decisions against actual Runtime and approval checks."""

import asyncio
import hashlib
import json
import secrets
import time
import unittest
from pathlib import Path

import test_runtime_principals as principals
import test_runtime_tool_invocations as invocations
from app.runtime.mcp_tool_transport import McpHttpTransport
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from dios_platform_mcp.approvals import TOOLS
from dios_platform_mcp.controls import enabled
from dios_platform_mcp.human_decision import encode, publish_decision
from dios_platform_mcp.server import create_app
from jsonschema import Draft202012Validator
from runtime_integration import serve


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class ApprovalIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        f = self.f = principals.PrincipalTests()
        await f.asyncSetUp()
        self.addAsyncCleanup(f.asyncTearDown)
        t = self.t = invocations.ToolInvocationTests()
        await t.asyncSetUp()
        self.addAsyncCleanup(t.asyncTearDown)
        self.config = f.root / "adapter.json"
        self.signer = Ed25519PrivateKey.generate()
        self.token = secrets.token_urlsafe(32)
        self.schema = json.loads(
            (Path(__file__).parents[1] / "result.schema.json").read_text()
        )
        f.console.db, f.console.scope, f.console.store, f.console.tools = (
            t.db,
            t.scope,
            t.store,
            t.gate,
        )
        self.runtime = await self.enterAsyncContext(serve(f.app))
        self.endpoint = await self.enterAsyncContext(serve(create_app(self.config)))
        self.grants = ["tool.read", "tool.approve"]
        await self.bind("operator:independent", "fixture-approval")

    async def bind(self, subject, credential):
        f = self.f
        row = f.directory["principals"]["b"]
        row["scope"] = self.t.scope
        row["subject"] = subject
        row["objects"][self.t.run["id"]] = self.grants
        f.save()
        self.principal = (await f.get("b", "identity")).json()["principal"]
        files = {}
        for name, data in (("approver", credential), ("upstream", f.tokens["b"])):
            path = f.root / name
            path.write_text(data)
            path.chmod(0o600)
            files[name + "_token_file"] = str(path)
            files[name + "_token_sha256"] = digest(data)
        self.binding = dict(
            enabled=True,
            expires_at=time.time() + 300,
            principal=self.principal,
            token_sha256=digest(self.token),
            controls=[t.name for t in TOOLS],
            approval=dict(
                directory=str(f.root),
                public_key=self.signer.public_key().public_bytes_raw().hex(),
                **{k: v for k, v in files.items() if k.startswith("approver")},
            ),
            **{k: v for k, v in files.items() if k.startswith("upstream")},
        )
        self.config.write_text(
            json.dumps(
                dict(
                    version=1,
                    audience="dios-platform",
                    upstream_url=self.runtime,
                    bindings=[self.binding],
                )
            )
        )

    async def call(self, item, read=False, **extra):
        args = dict(run_id=item["run_id"], invocation_id=item["id"])
        if not read:
            args["expected_version"] = item["version"]
        name = TOOLS[0 if read else 1].name
        async with McpHttpTransport().open(
            {"url": self.endpoint + "/mcp"}, {"Authorization": "Bearer " + self.token}
        ) as channel:
            response = await channel.call(name, {**args, **extra}, "call")
        Draft202012Validator(self.schema).validate(response)
        for secret in [
            self.token,
            self.f.tokens["b"],
            "fixture-approval",
            "fixture-self",
            '"arguments"',
            '"signature"',
        ]:
            self.assertNotIn(secret, json.dumps(response))
        data = json.loads(response["content"][0]["text"])
        print(
            json.dumps(
                dict(
                    tool=name,
                    result=data.get("error", data.get("approval_state")),
                    status=data.get("status"),
                    version=data.get("version"),
                )
            )
        )
        return data

    def sign(self, item, decision="approved"):
        return publish_decision(
            directory=self.f.root,
            signer=self.signer,
            origin=self.runtime,
            principal=self.principal,
            reviewed=item,
            decision=decision,
        )

    async def test_approve_deny_replay_readback(self):
        for decision in ("approved", "denied"):
            item = await self.t.request(decision)
            self.assertEqual((await self.call(item, True))["approval_state"], "pending")
            self.assertEqual(
                (await self.call(item))["error"], "INDEPENDENT_DECISION_REQUIRED"
            )
            self.assertEqual(
                (await self.call(item, decision=decision))["error"], "INVALID_ARGUMENTS"
            )
            self.sign(item, decision)
            with self.assertRaises(FileExistsError):
                self.sign(item, decision)
            responses = await asyncio.gather(self.call(item), self.call(item))
            self.assertEqual(
                sum(x.get("approval_state") == decision for x in responses), 1
            )
            self.assertEqual((await self.call(item))["error"], "VERSION_CONFLICT")
            after = await self.call(item, True)
            self.assertEqual(after["approval_state"], decision)
            self.assertEqual(after["version"], item["version"] + 1)
        self.assertEqual(self.t.transport.calls, [])

    async def test_independent_identity_object_and_expiry(self):
        item = await self.t.request()
        record = self.sign(item)
        original = json.loads(record.read_text())
        value = original["value"]
        value["decision"] = "denied"
        record.write_text(json.dumps(original))
        self.assertEqual(
            (await self.call(item))["error"], "INDEPENDENT_DECISION_REQUIRED"
        )
        value.update(issued_at=int(time.time()) - 61, expires_at=int(time.time()) - 1)
        original["signature"] = self.signer.sign(encode(value)).hex()
        record.write_text(json.dumps(original))
        self.assertEqual((await self.call(item))["error"], "DECISION_EXPIRED")
        record.unlink()
        self.sign(item)
        self.grants.remove("tool.approve")
        self.f.save()
        self.assertEqual((await self.call(item))["status"], 404)
        self.grants.append("tool.approve")
        await self.bind("operator:test", "fixture-self")
        self.assertEqual(
            (await self.call(item))["error"], "INDEPENDENT_DECISION_REQUIRED"
        )
        record.unlink()
        self.sign(item)
        self.assertEqual(
            (await self.call(item))["error"], "APPROVER_MUST_BE_INDEPENDENT"
        )
        self.assertEqual((await self.call(item, True))["approval_state"], "pending")
        self.assertFalse(enabled({}, TOOLS[1].name))
        self.assertFalse(enabled(dict(controls=[TOOLS[1].name]), TOOLS[1].name))

    async def test_wrong_invocation_or_approver_token(self):
        from dios_platform_mcp.human_decision import record_path

        first = await self.t.request("first")
        second = await self.t.request("second")
        path = self.sign(first)
        foreign = record_path(self.f.root, second)
        foreign.write_bytes(path.read_bytes())
        foreign.chmod(0o600)
        self.assertEqual(
            (await self.call(second))["error"], "INDEPENDENT_DECISION_REQUIRED"
        )
        await self.bind("operator:independent", "fixture-self")
        self.assertEqual((await self.call(first))["error"], "AUTH_APPROVER_MISMATCH")
        self.assertEqual((await self.call(first, True))["approval_state"], "pending")

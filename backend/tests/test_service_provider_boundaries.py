"""One Service, independent application and provider grants, no implicit delegation."""

import hashlib
import json
import os
import unittest
from pathlib import Path

import test_service_tool_gateway as fixture
from app.db import database
from app.runtime.store import digest
from app.services.service_runs import identity
from sqlalchemy import select


class ProviderBoundaries(unittest.IsolatedAsyncioTestCase):
    client = fixture.GatewayTests.client
    events = fixture.GatewayTests.events
    save = fixture.GatewayTests.save

    async def asyncSetUp(self):
        await fixture.GatewayTests.asyncSetUp(self)
        # A and B can write to the application. Only A may delegate work.
        # C has no business provider. The same Agent instance serves all three.
        self.profile.config.tools.append("draft")
        catalog = Path(self.policy["catalog_file"])
        registry = json.loads(catalog.read_text())
        definition = dict(registry["tools"]["submit"])
        definition.pop("permission")
        definition.pop("enabled")
        definition.update(name="draft", url="http://localhost:22222/mcp")
        permission = dict(
            registry["tools"]["submit"]["permission"],
            resource_id="business/draft",
            resource_version=digest(definition),
        )
        registry["tools"]["draft"] = dict(
            definition, enabled=True, permission=permission
        )
        catalog.write_text(json.dumps(registry))
        pin = digest(permission)
        self.policy["resources"]["draft"] = {
            "audience": "business",
            "description": "Draft",
            "permission": pin,
        }
        for key, name in (("applications", "app"), ("agents", "agent")):
            if pin not in self.policy[key][name]:
                self.policy[key][name] = [*self.policy[key][name], pin]
        for who in ("a", "b"):
            credential = self.root / ("business-" + who)
            credential.write_text("business-credential-" + who)
            ref = "business-" + who
            self.users[who]["business"] = ref
            self.policy["bindings"][ref] = dict(
                self.policy["bindings"]["ref-" + who],
                audience="business",
                allow=[pin],
                token_file=str(credential),
                token_sha256=hashlib.sha256(credential.read_bytes()).hexdigest(),
            )
        self.users["c"] = {"provider": "ref-c"}
        path = self.root / "c"
        path.write_text("credential-c")
        self.policy["bindings"]["ref-c"] = dict(
            self.policy["bindings"]["ref-a"],
            sub="c",
            token_file=str(path),
            token_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        self.save()
        file = Path(os.environ["DIOS_SERVICE_POLICY_FILE"])
        app = identity.policy().applications["app"]
        app.agents["agent"] = self.users
        file.write_text(identity.Policy(applications={"app": app}).model_dump_json())
        async with database.async_session() as db:
            for turn in await db.scalars(select(identity.Turn)):
                turn.grants = self.users[turn.sub]
                turn.policy_hash = identity.fingerprint(app, turn)
            await db.commit()

    async def test_business_access_never_implies_permission_to_delegate(self):
        async with self.app.router.lifespan_context(self.app):
            for who in ("a", "b", "c"):
                async with self.client(who) as client:
                    names = {t.name for t in (await client.list_tools()).tools}
                    self.assertIn("lookup", names)
                    self.assertEqual("draft" in names, who != "c")
                    self.assertEqual("submit" in names, who != "b")
                    draft = await client.call_tool("draft", {"text": "private-body"})
                    self.assertEqual(draft.isError, who == "c")
                    submit = await client.call_tool("submit", {"text": "private-body"})
                    self.assertEqual(submit.isError, who == "b")
        self.assertEqual(
            [(h["Authorization"], n) for h, n, _ in self.upstream.calls],
            [
                ("Bearer business-credential-a", "draft"),
                ("Bearer credential-a", "submit"),
                ("Bearer business-credential-b", "draft"),
                ("Bearer credential-c", "submit"),
            ],
        )
        events = await self.events()
        self.assertEqual(
            sum(x.outcome == "succeeded" and x.tool != "tools/list" for x in events), 4
        )
        self.assertTrue(
            any(x.outcome == "denied" and x.tool == "submit" for x in events)
        )

    async def test_mismatched_business_credential_does_not_fall_back_to_platform(self):
        row = self.policy["bindings"]["business-a"]
        row["sub"] = "b"
        self.save()
        async with (
            self.app.router.lifespan_context(self.app),
            self.client("a") as client,
        ):
            self.assertTrue((await client.call_tool("draft", {})).isError)
            self.assertFalse((await client.call_tool("lookup", {})).isError)
        self.assertEqual(
            [(h["Authorization"], n) for h, n, _ in self.upstream.calls],
            [("Bearer credential-a", "lookup")],
        )
        await self.events()

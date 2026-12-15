"""Live principal, real profile digest, temporary DB and observed lifecycle boundary."""

import asyncio
import hashlib
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import test_runtime_principals as fixtures
from app.api.os import agent_targets
from app.config import settings
from app.db import database
from app.models.tables import Agent, ManagedServiceCall
from app.services import agent_runtime, managed_runtime, service_profiles
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


class AgentTargets(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        f = self.f = fixtures.PrincipalTests()
        await f.asyncSetUp()
        self.addAsyncCleanup(f.asyncTearDown)
        self.root = f.root.resolve()
        f.app.include_router(agent_targets.router, prefix="/api/os")
        engine = create_async_engine(
            "sqlite+aiosqlite:///" + str(self.root / "agent.sqlite")
        )
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as c:
            await c.run_sync(database.Base.metadata.create_all)
        self.session = async_sessionmaker(engine, expire_on_commit=False)
        self.enterContext(patch.object(database, "async_session", self.session))
        self.enterContext(
            patch.object(settings, "managed_runtime_lock_dir", str(self.root / "locks"))
        )
        self.enterContext(patch.object(settings, "runtime_scope", "one"))
        self.adapter = AsyncMock()
        self.adapter.observe.return_value = SimpleNamespace(alive=False, state="absent")
        self.enterContext(
            patch.object(managed_runtime, "managed_adapter", return_value=self.adapter)
        )
        self.health = self.enterContext(
            patch.object(agent_runtime, "_health_check", return_value=True)
        )
        async with self.session() as db:
            for agent in ("front", "target"):
                db.add(
                    Agent(
                        id=agent,
                        name="Test",
                        workspace_path=str(self.root),
                        model="old",
                        system_prompt="private",
                    )
                )
            await db.commit()
        self.file = self.root / "grants.json"
        apps = self.root / "apps.json"
        apps.write_text(
            json.dumps(
                dict(
                    applications={
                        "app": dict(
                            issuer="test",
                            audience="svc",
                            public_key="fixture",
                            token_sha256="a" * 64,
                            agents={"front": {}},
                        )
                    }
                )
            )
        )
        profile = self.root / "agent.json"
        profile.write_text(
            json.dumps(
                dict(
                    provider="openai",
                    model="approved",
                    base_url="https://model.example.invalid",
                    skills=["check"],
                    tools=["lookup"],
                    tool_gateway="https://example.invalid/v1/service-tools/mcp",
                )
            )
        )
        self.skill = self.root / "SKILL.md"
        self.skill.write_text("---\nname: check\ndescription: Check a sample\n---\nCheck")

        def source(path):
            return dict(
                path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest()
            )

        profiles = self.root / "service-profiles.json"
        profiles.write_text(
            json.dumps(
                dict(
                    version=1,
                    agents={
                        "target": dict(
                            profile_id="approved-v1",
                            config=source(profile),
                            skills={"check": source(self.skill)},
                            secret=dict(ref="model/test", version="v1"),
                        )
                    },
                )
            )
        )
        self.enterContext(
            patch.dict(
                os.environ,
                DIOS_AGENT_TARGETS_FILE=str(self.file),
                DIOS_SERVICE_POLICY_FILE=str(apps),
                DIOS_SERVICE_PROFILES_FILE=str(profiles),
            )
        )
        self.grant = dict(
            principal=(await f.get("a", "identity")).json()["principal"],
            target="target",
            caller_agent="front",
            configure=True,
            profile_digest=service_profiles.read_profile("target").digest,
        )
        self.save()
        self.url = "/api/os/runtime/agent-targets/target"

    def save(self):
        self.file.write_text(json.dumps(dict(version=1, grants=[self.grant])))

    async def request(self, body=None, status=200, *, who="a", url=None):
        headers = self.f.headers_for(who) if who else self.f.headers
        response = await self.f.client.request(
            "GET" if body is None else "POST",
            url or self.url,
            headers=headers,
            json=body,
        )
        self.assertEqual(response.status_code, status, response.text)
        self.assertNotIn("private", response.text)
        self.assertNotIn("model/test", response.text)
        return response.json()

    async def body(self):
        current = await self.request()
        return dict(
            expected_version=current["version"],
            profile_digest=current["profile_digest"],
        )

    async def test_configure_requires_current_authority_and_version(self):
        self.assertEqual(
            (await self.request(url=self.url.rsplit("/", 1)[0]))["items"],
            [dict(agent_id="target", can_configure=True)],
        )
        request = await self.body()
        await self.request(request, 403, who="b")
        await self.request(request, 403, who=None)
        await self.request(dict(request, profile_digest="a" * 64), 409)
        await self.request(dict(request, env={"key": "injected"}), 422)
        self.grant["configure"] = False
        self.save()
        await self.request(request, 403)
        self.grant["configure"] = True
        self.save()
        result = await self.request(request)
        self.assertTrue(result["configured"])
        self.assertEqual(result["tools"], ["lookup"])
        self.assertNotEqual(request["expected_version"], result["version"])
        await self.request(request, 409)
        self.assertEqual(result, await self.request())
        async with self.session() as db:
            target = await db.get(Agent, "target")
            self.assertEqual(
                (
                    target.model,
                    target.skills,
                    target.system_prompt,
                    target.env,
                    target.mcp_server_ids,
                ),
                ("approved", ["check"], "private", {}, []),
            )
        self.adapter.start.assert_not_awaited()

    async def test_cannot_edit_front_or_replace_profile(self):
        self.grant["target"] = "front"
        self.save()
        await self.request(status=403, url="/api/os/runtime/agent-targets/front")
        self.grant["target"] = "target"
        self.save()
        request = await self.body()
        self.skill.write_text("Changed")
        await self.request(request, 409)

    async def test_health_and_drain(self):
        request = await self.body()
        self.adapter.observe.return_value = SimpleNamespace(alive=True, state="running")
        self.adapter.endpoint.return_value = "http://internal"
        result = await self.request()
        self.assertTrue(result["healthy"])
        self.assertFalse(result["applied_version_verified"])
        await self.request(request, 409)
        self.adapter.observe.return_value = SimpleNamespace(alive=False, state="absent")
        async with self.session() as db:
            db.add(
                ManagedServiceCall(
                    id="call", scope="one", agent_id="target", dispatched=True
                )
            )
            await db.commit()
        await self.request(request, 409)
        self.adapter.stop.assert_not_awaited()

    async def test_parallel_versions(self):
        request = await self.body()

        async def post():
            return (
                await self.f.client.post(
                    self.url, headers=self.f.headers_for("a"), json=request
                )
            ).status_code

        self.assertCountEqual(await asyncio.gather(post(), post()), [200, 409])

    async def test_target_revoked_before_commit(self):
        body = await self.body()

        def remove_binding(*args, **kwargs):
            self.file.write_text(json.dumps(dict(version=1, grants=[])))
            return original(*args, **kwargs)

        original = service_profiles.checked_profile
        with patch.object(
            service_profiles, "checked_profile", side_effect=remove_binding
        ):
            await self.request(body, 403)
        async with self.session() as db:
            agent = await db.get(Agent, "target")
            self.assertEqual(agent.model, "old")

    async def test_no_ambient_credentials_or_changed_workspace(self):
        request = await self.body()
        async with self.session() as db:
            row = await db.get(Agent, "target")
            row.workspace_path += "/different"
            await db.commit()
        await self.request(request, 409)
        request = await self.body()
        async with self.session() as db:
            row = await db.get(Agent, "target")
            row.env = {"key": "private"}
            await db.commit()
        await self.request(request, 409)

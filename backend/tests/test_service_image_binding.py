import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text

from app.api.os import agents
from app.config import settings
from app.db import database
from app.models.schemas import AgentCreate, AgentUpdate
from app.models.tables import Agent
from app.runtime.database import RuntimeErrorCode
from tests import test_managed_runtime as fixtures


class ServiceImageTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.ManagedRuntimeTests.asyncSetUp
    asyncTearDown = fixtures.ManagedRuntimeTests.asyncTearDown
    image = {"ref": "service:test", "id": "sha256:" + "a" * 64}

    async def test_list_local_unique_allowed_images(self):
        self.assertEqual(await agents.service_images(), [])
        self.adapter.local_image_id.side_effect = [None, self.image["id"], self.image["id"]]
        with patch.object(settings, "service_images", ["gone", self.image["ref"], "alias"]):
            self.assertEqual(await agents.service_images(), [self.image])
        self.adapter.local_image_id.side_effect = RuntimeErrorCode("RUNTIME_UNAVAILABLE")
        with patch.object(settings, "service_images", ["missing"]), self.assertRaises(HTTPException) as e:
            await agents.service_images()
        self.assertEqual(e.exception.status_code, 503)

    async def test_create_revalidates_before_any_write(self):
        path = self.root / "unused"
        async with self.sessions() as db:
            for mode, allowed, actual, status in (
                ("task", True, self.image["id"], 422),
                ("service", False, self.image["id"], 422),
                ("service", True, None, 409),
                ("service", True, "sha256:" + "b" * 64, 409),
            ):
                self.adapter.local_image_id.return_value = actual
                with patch.object(settings, "service_images", [self.image["ref"]] if allowed else []):
                    body = AgentCreate(name="new", mode=mode, service_image=self.image, workspace_path=str(path))
                    with self.assertRaises(HTTPException) as e:
                        await agents.create_agent(body, db)
                    self.assertEqual(e.exception.status_code, status)
                    self.assertFalse(path.exists())
                    self.assertFalse(db.new)

    async def test_selection_survives_read_but_not_mode_change(self):
        self.adapter.local_image_id.return_value = self.image["id"]
        async with self.sessions() as db:
            with patch.object(settings, "service_images", [self.image["ref"]]):
                saved = await agents.create_agent(AgentCreate(name="new", service_image=self.image), db)
            key = saved["id"]
            db.expire_all()
            self.assertEqual((await db.get(Agent, key)).service_image, self.image)
            edited = await agents.update_agent(key, AgentUpdate(service_image={"ref":"other"}), db)
            self.assertEqual(edited["service_image"], self.image)
            edited = await agents.update_agent(key, AgentUpdate(mode="task"), db)
            self.assertIsNone(edited["service_image"])
            other = await agents.create_agent(AgentCreate(name="default"), db)
            self.assertIsNone(other["service_image"])

    def test_old_database_upgrade_is_idempotent(self):
        with create_engine("sqlite://").begin() as c:
            c.execute(text("CREATE TABLE agents (id TEXT PRIMARY KEY)"))
            c.execute(text("INSERT INTO agents VALUES ('old')"))
            database._add_service_image(c)
            database._add_service_image(c)
            self.assertEqual(len(inspect(c).get_columns("agents")), 2)
            self.assertIsNone(c.scalar(text("SELECT service_image FROM agents")))

    async def test_dispatched_caller_cannot_exempt_itself_from_busy_check(self):
        from app.services import managed_admission
        async with self.sessions() as db:
            key = await managed_admission.begin_call(db, "agent")
            await managed_admission.dispatch(key)
            with self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_BUSY"):
                await managed_admission.require_idle(db, "agent", key)
            await managed_admission.finish(key, complete=False)
            with self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_BUSY"):
                await managed_admission.require_idle(db, "agent", None)

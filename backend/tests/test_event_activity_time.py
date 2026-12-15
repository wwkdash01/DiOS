"""Event activity times must refer to the same instants for SQLite and aware records."""

from datetime import datetime, timedelta, timezone
import unittest

from fastapi import FastAPI
import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.os import events
from app.db.database import Base, get_db
from app.models.tables import Agent, A2ATask, EventLog


class ActivityTimes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        session = async_sessionmaker(engine, expire_on_commit=False)
        now = datetime.now(timezone.utc)
        async with session() as db:
            db.add(Agent(id="agent", name="test"))
            db.add(EventLog(id="event", source="manual/test", event_type="git.push", cloud_event={},
                            created_at=now - timedelta(minutes=1)))
            for state in ("working", "completed"):
                db.add(A2ATask(id=state, status=state, agent_id="agent", context_id="event", message={},
                               created_at=now - timedelta(seconds=6), updated_at=now - timedelta(seconds=2)))
            await db.commit()

        async def scoped_db():
            async with session() as db:
                yield db

        app = FastAPI()
        app.include_router(events.router)
        app.dependency_overrides[get_db] = scoped_db
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    async def test_sqlite_gantt(self):
        data = (await self.client.get("/events/activity-gantt")).json()
        self.assertTrue(data["timeline_end"].endswith("+00:00"))
        self.check_rows(data["bars"], "end_at")

    async def test_sqlite_event_overview(self):
        data = (await self.client.get("/events/event/activity-overview")).json()
        self.assertIsNotNone(datetime.fromisoformat(data["timeline_start"]).tzinfo)
        self.check_rows(data["items"], "ended_at")

    def check_rows(self, rows, end):
        items = {row["status"]: row for row in rows}
        self.assertEqual(items["completed"]["duration_ms"], 4000)
        self.assertGreaterEqual(items["working"]["duration_ms"], 6000)
        self.assertIsNone(items["working"][end])
        self.assertIsNotNone(datetime.fromisoformat(items["completed"][end]).tzinfo)

    def test_aware_offset_preserves_instant(self):
        source = datetime(2026, 1, 1, 9, tzinfo=timezone(timedelta(hours=8)))
        self.assertEqual(events._activity_utc(source).isoformat(), "2026-01-01T01:00:00+00:00")

"""No trace discovery by default. Recheck object grants before returning it."""

import unittest

import test_platform as fixtures
from dios_platform_mcp import traces


class TraceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        f = self.f = fixtures.PlatformTests()
        f.addCleanup = self.addCleanup
        f.addAsyncCleanup = self.addAsyncCleanup
        await f.asyncSetUp()
        self.span = {
            "id": "0",
            "phase": "run",
            "parent_id": None,
            "duration_ms": 9,
            "source": "control",
            "start_ms": 0,
            "state": "succeeded",
            "session_id": "private",
            "output": "private",
        }
        self.data = {
            "mode": "task",
            "run_id": "r",
            "spans": [self.span],
            "truncated": False,
        }
        original = f.respond
        f.respond = lambda url: (
            (200, self.data) if url == "/api/os/runtime/runs/r/trace" else original(url)
        )

    async def test_opt_in_and_no_raw_data(self):
        f = self.f
        async with f.session() as client:
            self.assertNotIn(
                traces.NAME, {t.name for t in (await client.list_tools()).tools}
            )
            await f.call("get_run_trace", {"run_id": "r"}, "CONTROL_NOT_GRANTED")
            f.binding["controls"] = [traces.NAME]
            f.save()
            self.assertIn(
                traces.NAME, {t.name for t in (await client.list_tools()).tools}
            )
            result = await f.call("get_run_trace", {"run_id": "r"})
            self.assertEqual(result["duration_ms"], 9)
            self.assertNotIn("session_id", result["spans"][0])
            self.data["run_id"] = "wrong"
            await f.call("get_run_trace", {"run_id": "r"}, "TRACE_MISMATCH")
            await f.call("get_run_trace", {"run_id": "../r"}, "INVALID_ARGUMENTS")

    async def test_tool_scope_rechecked_after_projection(self):
        f = self.f
        f.binding["controls"] = [traces.NAME]
        f.save()
        self.data["spans"].append(
            {
                **self.span,
                "id": "1",
                "parent_id": "0",
                "phase": "mcp",
                "tool_id": "sample",
                "invocation_id": "once",
                "source": "tool_ledger",
            }
        )
        async with f.session():
            await f.call("get_run_trace", {"run_id": "r"}, "TRACE_PERMISSIONS_CHANGED")
            f.actions.append("tool.read")
            data = await f.call("get_run_trace", {"run_id": "r"})
            self.assertEqual(data["spans"][1]["invocation_id"], "once")
            f.actions.remove("run.read")
            await f.call("get_run_trace", {"run_id": "r"}, "TRACE_NOT_VISIBLE")

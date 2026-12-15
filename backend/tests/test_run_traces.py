"""Use actual app ledgers, authorization and the Service HTTP boundary."""

import unittest
from unittest.mock import patch

import test_runtime_principals as principal
import test_runtime_task_console as task
import test_service_runs as service
from app.config import settings
from app.services.run_traces import Timeline
from app.services.run_traces.service import ServiceTiming
from app.services.service_tool_gateway.audit import ServiceToolEvent


class ServiceTraceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = service.ServiceRuns.asyncSetUp
    path = service.ServiceRuns.path
    save = service.ServiceRuns.save
    image = service.ServiceRuns.image
    post = service.ServiceRuns.post
    headers = service.ServiceRuns.headers
    state = service.ServiceRuns.state
    held = service.ServiceRuns.held
    cancel = service.ServiceRuns.cancel

    async def trace(self, run="r", user="a", headers=None):
        return await self.client.post(
            self.path + "/" + run + "/trace",
            json={"threadId": "a"},
            headers=headers or self.headers(run, user, "a", action="trace"),
        )

    async def test_own_trace_is_single_use_and_ignores_inbound_context(self):
        inbound = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"
        response = await self.post(
            headers={**self.headers(), "traceparent": inbound, "baggage": "secret"}
        )
        self.assertEqual(response.status_code, 200)
        parent = self.received["r"][0].headers["traceparent"]
        self.assertNotEqual(parent, inbound)
        self.assertNotIn("baggage", self.received["r"][0].headers)
        headers = self.headers(action="trace")
        traced = await self.trace(headers=headers)
        self.assertEqual(traced.status_code, 200, traced.text)
        data = traced.json()
        self.assertEqual(data["call_id"], response.headers["X-Call-Id"])
        self.assertEqual(
            parent, "00-" + data["trace_id"] + "-" + data["upstream_span_id"] + "-01"
        )
        self.assertEqual(data["missing"]["model"], "NOT_INSTRUMENTED")
        self.assertIsNone(data["model_id"])
        stages = {s["phase"]: s for s in data["spans"]}
        self.assertGreaterEqual(
            stages["first_text"]["duration_ms"], stages["first_event"]["duration_ms"]
        )
        self.assertNotIn(self.token, traced.text)
        self.assertNotIn("hello", traced.text)
        self.assertNotIn("ref-a", traced.text)
        self.assertEqual((await self.trace(headers=headers)).status_code, 409)
        self.assertEqual((await self.trace(user="b")).status_code, 404)
        self.assertEqual(
            (await self.trace(headers=self.headers(action="cancel"))).status_code, 401
        )
        self.users["a"] = {}
        self.save()
        self.assertEqual((await self.trace()).status_code, 403)

    async def test_service_gateway_audit_and_operator_isolation(self):
        result = await self.post()
        call = result.headers["X-Call-Id"]
        turn, _ = await self.state("r")
        event = ServiceToolEvent.start(turn, "lookup", {"query": "private"})
        await event.record("dispatch", "result_unknown", "DISPATCH_RESERVED")
        await event.record(
            "receipt", "succeeded", "TOOL_RECEIPT_VALIDATED", receipt="private"
        )
        member = await self.trace()
        self.assertNotIn("lookup", member.text)
        self.assertNotIn("private", member.text)
        operator = task.TaskConsoleTests()
        await operator.asyncSetUp()
        self.addAsyncCleanup(operator.asyncTearDown)
        path = "/api/os/runtime/service-traces"
        self.assertEqual((await operator.client.get(path)).status_code, 401)
        page = (await operator.client.get(path, headers=operator.headers)).json()
        self.assertEqual(page["items"][0]["call_id"], call)
        view = await operator.client.get(path + "/" + call, headers=operator.headers)
        self.assertNotIn("private", view.text)
        self.assertEqual(view.json()["model_id"], "demo")
        tools = [s for s in view.json()["spans"] if s["phase"] == "mcp"]
        self.assertEqual(tools[0]["tool_id"], "lookup")
        self.assertGreaterEqual(tools[0]["duration_ms"], 0)
        with patch.object(settings, "runtime_scope", "other"):
            self.assertEqual(
                (
                    await operator.client.get(
                        path + "/" + call, headers=operator.headers
                    )
                ).status_code,
                404,
            )

    async def test_absent_timing_and_cancellation_do_not_create_model_estimates(self):
        run, _ = await self.held("slow")
        await self.cancel("slow")
        await run
        observed = await self.trace("slow")
        self.assertEqual(observed.status_code, 200, observed.text)
        call = observed.json()["call_id"]
        async with self.db() as db:
            await db.delete(await db.get(ServiceTiming, call))
            await db.commit()
        missing = (await self.trace("slow")).json()
        self.assertIsNone(missing["duration_ms"])
        self.assertEqual(missing["missing"]["run"], "NOT_RECORDED")


class TaskTraceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = principal.PrincipalTests.asyncSetUp
    asyncTearDown = principal.PrincipalTests.asyncTearDown
    save = principal.PrincipalTests.save
    headers_for = principal.PrincipalTests.headers_for
    get = principal.PrincipalTests.get
    submit_as = principal.PrincipalTests.submit_as
    finish = principal.PrincipalTests.finish

    async def test_only_authorized_subjects_and_redacted_ids(self):
        run = await self.submit_as("a")
        path = "runs/" + run["id"] + "/trace"
        self.assertEqual((await self.get("a", "service-traces")).status_code, 403)
        self.assertEqual((await self.get("b", path)).status_code, 404)
        before = await self.get("a", path)
        self.assertIsNone(before.json()["duration_ms"])
        await self.finish()
        view = await self.get("a", path)
        self.assertEqual(view.status_code, 200, view.text)
        data = view.json()
        self.assertEqual(data["mode"], "task")
        self.assertGreaterEqual(data["duration_ms"], 0)
        self.assertNotIn("PRIVATE_EXAMPLE", view.text)
        self.assertNotIn("output_excerpt", view.text)
        self.assertIn("model", data["unknown"])
        self.assertIn("attempt", {s["phase"] for s in data["spans"]})
        self.directory["principals"]["b"]["objects"][run["id"]] = ["run.read"]
        self.save()
        self.assertEqual((await self.get("b", path)).status_code, 200)
        self.directory["principals"]["b"]["objects"].clear()
        self.save()
        self.assertEqual((await self.get("b", path)).status_code, 404)

    def test_clock_anomaly_and_bounded_rows(self):
        trace = Timeline("task", "id", "running", 20, None)
        trace.interval("queue", 10, 5, "runtime_ledger")
        self.assertIsNone(trace.spans[-1]["duration_ms"])
        self.assertEqual(trace.missing["queue"], "CLOCK_ANOMALY")
        for _ in range(300):
            trace.add("phase", 0, None, "test")
        self.assertEqual(len(trace.spans), 256)
        self.assertTrue(trace.data["truncated"])


class TaskLedgerTraceTests(unittest.IsolatedAsyncioTestCase):
    async def test_dispatch_observation_excludes_arguments_and_results(self):
        import test_runtime_tool_invocations as calls
        from app.services.run_traces.task import tools
        from app.services.task_console import TaskConsole

        fixture = calls.ToolInvocationTests()
        await fixture.asyncSetUp()
        self.addAsyncCleanup(fixture.asyncTearDown)
        item = await fixture.approve(
            await fixture.request(arguments={"query": "private-argument"})
        )
        run = fixture.run["id"]
        await fixture.gate.dispatch(run, item["id"], item["version"])
        console = TaskConsole(
            fixture.db, fixture.scope, fixture.root, fixture.root / "artifacts"
        )
        tree = Timeline("task", run, "executing", fixture.run["created_at"], None)
        await tools(
            console,
            run,
            tree,
            {
                fixture.attempt["id"]: (
                    "0",
                    {"id": fixture.attempt["id"], "session_id": None},
                )
            },
        )
        spans = tree.result()["spans"]
        self.assertEqual([s["phase"] for s in spans], ["run", "tool_approval", "mcp"])
        self.assertEqual(spans[-1]["invocation_id"], item["id"])
        self.assertIsNone(spans[-1]["session_id"])
        self.assertNotIn("private-argument", str(spans))
        self.assertGreaterEqual(spans[-1]["duration_ms"], 0)

"""Exercise the real authorization, Worker, database, HTTP and invocation ledger."""

import asyncio
import json
import unittest
from unittest.mock import patch

import test_runtime_principals as principals
from app.runtime.adapter import Mount
from app.runtime.database import RuntimeErrorCode
from app.runtime.external_input_schema import questions
from app.runtime.store import digest
from app.runtime.tool_catalog import FileToolCatalog
from app.runtime.tool_invocations import ToolInvocations
from app.runtime.worker import Worker, read_profile
from app.runtime.worker_tool_channel import WorkerToolChannel, profile_policy
from test_runtime_tool_invocations import RecordingTransport
from test_runtime_worker import FakeAdapter, protocol
from work_auth_fixtures import policy_fixture


class ExternalInputTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        f = self.f = principals.PrincipalTests()
        await f.asyncSetUp()
        self.addAsyncCleanup(f.asyncTearDown)
        f.profile["tool_channel"] = dict(
            tools={"lookup": "search"}, external_input={"timeout_seconds": 600}
        )
        f.profile["launch"]["user"] = "1000:1000"
        path = f.profiles / "review.json"
        path.write_text(json.dumps(f.profile))
        _, self.spec = read_profile(path)
        _, descriptor = policy_fixture(f.root, "review", self.spec)
        registration = dict(
            enabled=True,
            transport="mcp-http",
            url="http://127.0.0.1:19999/mcp",
            name="search",
            approval_required=False,
            input_schema={
                "type": "object",
                "properties": {"q": {"type": "string"}},
                "required": ["q"],
                "additionalProperties": False,
            },
            result_schema={
                "type": "object",
                "required": ["content"],
                "properties": {"content": {"type": "array"}},
            },
        )
        permission = dict(
            action="repository.search",
            resource_kind="mcp_tool",
            resource_id="review/search",
            resource_version=digest(
                {k: v for k, v in registration.items() if k != "enabled"}
            ),
            constraint_revision="test-policy",
        )
        registration["permission"] = permission
        catalog = f.root / "tools.json"
        catalog.write_text(
            json.dumps({"version": 1, "tools": {"search": registration}})
        )
        config = json.loads(f.policy.path.read_text())
        config["identity_catalog"] = str(f.identities)
        for layer in config["profiles"]["review"]["permissions"].values():
            layer.append(permission)
        f.policy.path.write_text(json.dumps(config))
        for row in f.directory["principals"].values():
            row["profiles"]["review"]["permissions"] = [
                *descriptor["permissions"]["caller"],
                permission,
            ]
        self.actions = f.directory["principals"]["a"]["profiles"]["review"]["actions"]
        self.actions.append("run.reply")
        f.save()
        self.store = f.console.store
        self.transport = RecordingTransport()
        self.gate = ToolInvocations(
            self.store,
            f.policy,
            FileToolCatalog(catalog),
            f.console.provider,
            self.transport,
        )
        self.run = (await f.submit_as("a"))["id"]
        self.path = "runs/" + self.run + "/question"
        self.ask = dict(
            question="How many?",
            call_id="ask-1",
            history=[
                dict(role="user", content="Compare"),
                dict(
                    role="assistant",
                    content="",
                    tool_calls=[
                        dict(
                            id="ask-1",
                            name="ask_user",
                            arguments={"question": "How many?"},
                        )
                    ],
                ),
            ],
        )
        self.body = dict(
            answer="200",
            expected_version=1,
            idempotency_key="once",
            operator="member-1",
        )

    async def execute(self, action, *, final=False, exit_code=0):
        adapter = FakeAdapter(protocol(complete=final), exit_code)
        adapter.name = "local-docker-v1"
        worker = Worker(
            self.store,
            adapter,
            "review",
            self.spec,
            self.f.console.provider,
            authorization_verifier=self.f.verifier,
            tool_gate=self.gate,
            poll_interval=0.01,
        )
        bind = WorkerToolChannel.bind_session

        async def connected(channel, session):
            await bind(channel, session)
            self.channel = channel
            await action()

        async def listen(channel):
            return Mount(str(self.f.root), "/run/dios-tools", True)

        with (
            patch.object(WorkerToolChannel, "listen", listen),
            patch.object(WorkerToolChannel, "bind_session", connected),
        ):
            result = await worker.once()
        self.assertTrue(adapter.removed, str(result))
        return result

    async def message(self, method, **params):
        return await self.channel.handle(dict(method=method, params=params))

    async def register(self):
        self.assertEqual((await self.message("describe"))["external_input"], "1.0")
        self.assertIsNone(await self.message("input.context"))
        self.q = await self.message("input.ask", **self.ask)
        self.url = "/api/os/runtime/" + self.path + "s/" + self.q["id"] + "/reply"
        self.assertIsNone((await self.f.get("a", self.path)).json()["question"])

    async def reply(self, who="a", **changes):
        return await self.f.client.post(
            self.url, headers=self.f.headers_for(who), json={**self.body, **changes}
        )

    async def test_handoff(self):
        arguments = {"q": "evidence"}

        async def first():
            self.ask["history"][-1]["tool_calls"].insert(
                0,
                dict(id="lookup-1", name="lookup", arguments=arguments, key="original"),
            )
            with self.assertRaisesRegex(RuntimeErrorCode, "INPUT_TOOL_MISMATCH"):
                await self.message("input.ask", **self.ask)
            item = await self.message(
                "request", tool="lookup", arguments=arguments, key="original"
            )
            with self.assertRaisesRegex(RuntimeErrorCode, "INPUT_TOOL_NOT_DISPATCHED"):
                await self.message("input.ask", **self.ask)
            self.item = await self.message("advance", invocation_id=item["id"])
            await self.register()

        result = await self.execute(first)
        self.assertEqual(result["state"], "waiting_input")
        self.assertEqual(
            (await self.f.get("a", self.path)).json()["question"]["text"], "How many?"
        )
        self.assertEqual((await self.f.get("b", self.path)).status_code, 404)
        self.assertEqual((await self.reply("b")).status_code, 404)
        self.assertEqual((await self.reply(expected_version=2)).status_code, 409)
        answers = await asyncio.gather(self.reply(), self.reply())
        for response in answers:
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["state"], "queued")
        for changes in [
            dict(answer="300"),
            dict(operator="member-2"),
            dict(idempotency_key="two"),
        ]:
            self.assertEqual((await self.reply(**changes)).status_code, 409)

        async def second():
            with self.assertRaisesRegex(RuntimeErrorCode, "INPUT_CONTEXT_REQUIRED"):
                await self.message(
                    "request", tool="lookup", arguments=arguments, key="new"
                )
            value = await self.message("input.context")
            self.assertEqual(value["history"], self.ask["history"])
            self.assertEqual(value["results"][0]["result"], self.item["result"])
            self.assertEqual(value["results"][1], dict(id="ask-1", answer="200"))
            await self.message(
                "verify_required",
                requirements=[dict(tool="lookup", arguments=arguments)],
            )
            for key in ("original", "new"):
                with self.assertRaisesRegex(
                    RuntimeErrorCode, "INPUT_TOOL_REPLAY_DENIED"
                ):
                    await self.message(
                        "request", tool="lookup", arguments=arguments, key=key
                    )

        resumed = await self.execute(second, final=True)
        self.assertEqual(resumed["state"], "succeeded")
        self.assertEqual(resumed["id"], self.run)
        self.assertEqual(len(resumed["attempts"]), 2)
        self.assertEqual(len(self.transport.calls), 1)
        self.assertEqual((await self.reply()).status_code, 200)

    async def test_expiry(self):
        await self.execute(self.register)
        async with self.store.db.transaction(self.store.scope) as c:
            await c.execute(questions.update().values(expires_at=0))
        self.assertEqual((await self.reply()).status_code, 409)
        self.assertEqual((await self.f.get("a", self.path)).json()["state"], "failed")

    async def test_cancel(self):
        result = await self.execute(self.register)
        await self.store.cancel(self.run, result["version"])
        self.assertEqual((await self.reply()).status_code, 409)
        self.assertEqual((await self.store.get(self.run))["state"], "cancelled")

    async def test_revoke(self):
        result = await self.execute(self.register)
        await self.store.revoke(self.run, result["version"])
        self.assertEqual((await self.reply()).status_code, 409)

    async def test_exit_failure(self):
        self.assertEqual(
            (await self.execute(self.register, exit_code=1))["state"], "failed"
        )
        self.assertEqual((await self.reply()).status_code, 409)

    async def test_conflicting_success(self):
        self.assertEqual(
            (await self.execute(self.register, final=True))["state"], "failed"
        )
        self.assertEqual((await self.reply()).status_code, 409)

    def test_invalid_profile(self):
        for v in (0, False, 86401, "1"):
            with self.assertRaisesRegex(
                RuntimeErrorCode, "TOOL_CHANNEL_PROFILE_INVALID"
            ):
                profile_policy(dict(tools={}, external_input={"timeout_seconds": v}))

    async def late(self):
        started = asyncio.Event()
        self.release = asyncio.Event()

        async def call(*args):
            self.transport.calls.append(args)
            started.set()
            await self.release.wait()
            return {"content": [{"type": "text", "text": "late"}], "isError": False}

        self.transport.call = call
        arguments = {"q": "evidence"}
        self.ask["history"][-1]["tool_calls"].insert(
            0, dict(id="lookup-1", name="lookup", arguments=arguments, key="late")
        )
        item = await self.message(
            "request", tool="lookup", arguments=arguments, key="late"
        )
        self.pending = asyncio.create_task(
            self.message("advance", invocation_id=item["id"])
        )
        self.channel.connections.add(self.pending)
        await asyncio.wait_for(started.wait(), 3)
        await self.register()

    async def test_late_result_and_stale_owner(self):
        await self.execute(self.late)
        self.assertEqual((await self.reply()).json()["state"], "waiting_input")
        self.assertIsNone((await self.f.get("a", self.path)).json()["question"])
        with self.assertRaisesRegex(RuntimeErrorCode, "STALE_OWNER"):
            await self.store.heartbeat(*self.channel.binding)
        self.release.set()
        await self.pending

        async def second():
            context = await self.message("input.context")
            self.assertEqual(
                context["results"][0]["result"]["content"][0]["text"], "late"
            )

        result = await self.execute(second, final=True)
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(len(self.transport.calls), 1)

    async def test_late_result_after_revoke(self):
        result = await self.execute(self.late)
        await self.store.revoke(self.run, result["version"])
        self.release.set()
        self.assertEqual((await self.pending)["state"], "succeeded")
        self.assertEqual((await self.reply()).status_code, 409)
        self.assertEqual((await self.store.get(self.run))["state"], "failed")

    async def test_two_questions_old_reply_cannot_answer_second(self):
        await self.execute(self.register)
        self.assertEqual((await self.reply()).status_code, 200)
        first_url = self.url

        async def next_question():
            previous = await self.message("input.context")
            self.ask["history"].append(
                dict(
                    role="assistant",
                    content="",
                    tool_calls=[
                        dict(
                            id="ask-2", name="ask_user", arguments={"question": "When?"}
                        )
                    ],
                )
            )
            self.ask.update(question="When?", call_id="ask-2")
            with self.assertRaisesRegex(RuntimeErrorCode, "INPUT_HISTORY_CHANGED"):
                await self.message(
                    "input.ask", **{**self.ask, "history": self.ask["history"][-1:]}
                )
            self.assertEqual(previous["results"][0]["answer"], "200")
            self.q = await self.message("input.ask", **self.ask)

        self.assertEqual((await self.execute(next_question))["state"], "waiting_input")
        self.assertEqual((await self.reply()).json()["question"]["id"], self.q["id"])
        self.url = (
            first_url.split("/questions/")[0] + "/questions/" + self.q["id"] + "/reply"
        )
        self.assertEqual((await self.reply()).status_code, 409)
        self.assertEqual(
            (await self.reply(answer="soon", idempotency_key="two")).json()["state"],
            "queued",
        )

        async def third():
            ctx = await self.message("input.context")
            self.assertEqual(
                ctx["results"],
                [dict(id="ask-1", answer="200"), dict(id="ask-2", answer="soon")],
            )

        self.assertEqual((await self.execute(third, final=True))["state"], "succeeded")

    async def test_unresolved_receipt_never_redispatches(self):
        self.transport.failure = True

        async def first():
            arguments = {"q": "evidence"}
            self.ask["history"][-1]["tool_calls"].insert(
                0,
                dict(id="lookup-1", name="lookup", arguments=arguments, key="unknown"),
            )
            item = await self.message(
                "request", tool="lookup", arguments=arguments, key="unknown"
            )
            self.assertEqual(
                (await self.message("advance", invocation_id=item["id"]))["state"],
                "result_unknown",
            )
            await self.register()

        await self.execute(first)
        for _ in range(2):
            self.assertEqual((await self.reply()).json()["state"], "waiting_input")
        self.assertEqual(len(self.transport.calls), 1)

    async def test_responses_exceeding_context_never_requeue(self):
        async def large(*args):
            return {
                "content": [{"type": "text", "text": "a" * 1024000}],
                "isError": False,
            }

        self.transport.call = large

        async def first():
            for key in ("first", "second"):
                args = {"q": key}
                self.ask["history"][-1]["tool_calls"].insert(
                    0, dict(id=key, name="lookup", arguments=args, key=key)
                )
                item = await self.message(
                    "request", tool="lookup", arguments=args, key=key
                )
                await self.message("advance", invocation_id=item["id"])
            await self.register()

        await self.execute(first)
        self.assertEqual((await self.reply()).status_code, 409)
        self.assertEqual((await self.f.get("a", self.path)).json()["state"], "failed")

    async def test_reconcile_crash_after_exit_receipt(self):
        from app.runtime.reconciliation import reconcile_run

        with patch("app.runtime.external_input.pause", side_effect=ConnectionError):
            with self.assertRaises(ConnectionError):
                await self.execute(self.register)
        self.assertEqual(
            (await self.store.get(self.run))["state"], "reconciliation_required"
        )
        adapter = FakeAdapter(protocol(complete=False))
        adapter.name = "local-docker-v1"
        run = await reconcile_run(
            self.store,
            adapter,
            self.f.console.provider,
            self.run,
            verifier=self.f.verifier,
        )
        self.assertEqual(run["state"], "waiting_input")
        self.assertEqual((await self.reply()).json()["state"], "queued")

    async def test_deadline_tie_and_migration_replay(self):
        from app.runtime.external_input import load, progress

        await self.execute(self.register)
        self.assertFalse((await self.store.db.migrate())["changed"])
        async with self.store.db.transaction(self.store.scope) as c:
            run = await self.store._run(c, self.run)
            q = await load(c, run)
            self.assertEqual(
                (await progress(c, self.store, run, q, q["expires_at"] - 0.01))[
                    "state"
                ],
                "waiting_input",
            )
            self.assertEqual(
                (await progress(c, self.store, run, q, q["expires_at"]))["state"],
                "failed",
            )
        self.assertEqual((await self.reply()).status_code, 409)

    async def test_interactive_reply_requires_explicit_permission(self):
        await self.execute(self.register)
        self.actions.remove("run.reply")
        self.f.save()
        self.assertEqual((await self.reply()).status_code, 404)
        self.assertEqual(
            (await self.f.get("a", self.path)).json()["question"]["id"], self.q["id"]
        )

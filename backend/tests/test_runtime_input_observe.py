"""Read-only observation while a Worker's original advance still owns dispatch."""
import asyncio
import json
import socket
import struct
import unittest
from unittest.mock import AsyncMock, Mock, patch

import test_runtime_external_input as fixtures
from app.runtime.database import RuntimeErrorCode
from app.runtime.worker_tool_channel import WorkerToolChannel


class ObserveTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.ExternalInputTests.asyncSetUp
    execute = fixtures.ExternalInputTests.execute
    message = fixtures.ExternalInputTests.message
    register = fixtures.ExternalInputTests.register
    reply = fixtures.ExternalInputTests.reply

    async def test_opt_in_only(self):
        channel = WorkerToolChannel(self.gate, (), {"tools": {"lookup": "search"}}, 1)
        with self.assertRaisesRegex(RuntimeErrorCode, "TOOL_CHANNEL_METHOD_DENIED"):
            await channel.handle(dict(method="input.observe", params={"invocation_id": "i"}))

    async def test_observe_does_not_dispatch_and_checks_ownership(self):
        async def check():
            self.assertIs((await self.message("describe"))["input_observe"], True)
            item = await self.message("request", tool="lookup", arguments={"q": "data"}, key="k")
            args = {"invocation_id": item["id"]}
            self.assertEqual(await self.message("input.observe", **args), item)
            self.assertEqual(self.transport.calls, [])
            with self.assertRaisesRegex(RuntimeErrorCode, "TOOL_CHANNEL_METHOD_DENIED"):
                await self.message("input.observe", **args, version=item["version"])
            with patch.object(self.channel, "session_id", None):
                with self.assertRaisesRegex(RuntimeErrorCode, "TOOL_SESSION_NOT_READY"):
                    await self.message("input.observe", **args)
            expired = dict(item, attempt_id=self.channel.binding[1], session_id=self.channel.session_id, expired=True)
            with patch.object(self.gate, "get", return_value=expired):
                with self.assertRaisesRegex(RuntimeErrorCode, "TOOL_AUTHORIZATION_EXPIRED"):
                    await self.message("input.observe", **args)
            for field in ("session_id", "attempt_id"):
                with patch.object(self.gate, "get", return_value={**item, "attempt_id": self.channel.binding[1],
                                 "session_id": self.channel.session_id, field: "other"}):
                    with self.assertRaisesRegex(RuntimeErrorCode, "TOOL_BINDING_CHANGED"):
                        await self.message("input.observe", **args)
            with patch.object(self.channel, "_owner", side_effect=RuntimeErrorCode("STALE_OWNER")):
                with self.assertRaisesRegex(RuntimeErrorCode, "STALE_OWNER"):
                    await self.message("input.observe", **args)
            done = await self.message("advance", **args)
            self.assertEqual(await self.message("input.observe", **args), self.channel.status(done))
            self.assertEqual(len(self.transport.calls), 1)

        self.assertEqual((await self.execute(check, final=True))["state"], "succeeded")

    async def test_peer_disconnect_after_dispatch_preserves_receipt(self):
        started, release = asyncio.Event(), asyncio.Event()
        original = self.transport.call
        writer = Mock()
        writer.wait_closed = AsyncMock()
        writer.write.side_effect = BrokenPipeError
        deny = AsyncMock()

        async def slow(*args):
            started.set()
            await release.wait()
            return await original(*args)

        self.transport.call = slow

        async def first():
            args = {"q": "evidence"}
            self.ask["history"][-1]["tool_calls"].insert(
                0, dict(id="lookup-1", name="lookup", arguments=args, key="once"))
            item = await self.message("request", tool="lookup", arguments=args, key="once")
            params = {"invocation_id": item["id"]}
            reader = asyncio.StreamReader()
            reader.feed_data(json.dumps(dict(method="advance", params=params)).encode() + b"\n")
            writer.get_extra_info.return_value.getsockopt.return_value = struct.pack("3i", 1, self.channel.uid, 1)
            self.channel._deny = deny
            self.pending = asyncio.create_task(self.channel._connection(reader, writer))
            await asyncio.wait_for(started.wait(), 3)
            observed = await self.message("input.observe", **params)
            self.assertEqual(observed["state"], "dispatched")
            self.assertEqual(set(observed), {"id", "state", "approval_state", "version", "expired", "reason"})
            self.assertFalse(self.pending.done())
            await self.register()

        with patch.object(socket, "SO_PEERCRED", getattr(socket, "SO_PEERCRED", 17), create=True):
            try:
                self.assertEqual((await self.execute(first))["state"], "waiting_input")
                self.assertEqual((await self.reply()).json()["state"], "waiting_input")
            finally:
                release.set()
            await asyncio.wait_for(self.pending, 3)
        writer.write.assert_called_once()
        deny.assert_not_awaited()

        async def second():
            context = await self.message("input.context")
            self.assertFalse(context["results"][0]["result"]["isError"])

        self.assertEqual((await self.execute(second, final=True))["state"], "succeeded")
        self.assertEqual(len(self.transport.calls), 1)

"""Optional offline Service capability check. No change to the signed Task suite."""

import argparse
import asyncio
import json
import os
import secrets
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]
from app.api import service_runs
from app.config import settings
from probes import Probe
from test_service_runs import ServiceRuns


class ContextProbe(ServiceRuns):
    async def test_image(self):
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        runner = Probe(options, root)
        runner.setup(self.stack, options.desktop_relay)
        self.stack.enter_context(patch.object(settings, "diagent_service_image", options.image))
        self.stack.enter_context(patch.dict(os.environ, DIOS_SERVICE_CONTEXT_IMAGE=options.image))
        self.stack.enter_context(patch.object(service_runs, "internal_client", httpx.AsyncClient))
        for provider in ("openai", "anthropic"):
            history = []
            async with runner.launch("service", provider) as (client, first):
                self.adapter.endpoint.return_value = str(client.base_url).rstrip("/")
                before = len(runner.logs())
                for invalid in (None, {}, [{"description": "x"}], [{"description": "x", "value": {}}]):
                    self.assertEqual((await self.post(context=invalid)).status_code, 400)
                self.assertEqual(len(runner.logs()), before)
                for count in (None, 0, 1, 2, 0):
                    history = await self.reference("a", count, history)
                await asyncio.gather(self.reference("a", 1), self.reference("b", 2))
                run = secrets.token_hex(8)
                before = len(runner.logs())
                slow = asyncio.create_task(self.post(
                    run, context=[dict(description="对象", value=secrets.token_hex(10))],
                    messages=[dict(role="user", id="slow", content="slow-turn")],
                ))
                async with asyncio.timeout(12):
                    while not any(r["event"] == "model" for r in runner.logs()[before:]):
                        await asyncio.sleep(.1)
                self.assertEqual((await self.cancel(run)).status_code, 202)
                self.assertIn("SERVICE_STOP_REQUESTED", (await slow).text)
                await self.reference("a", 0)
            async with runner.launch("service", provider) as (client, second):
                self.assertNotEqual(first, second)
                self.adapter.endpoint.return_value = str(client.base_url).rstrip("/")
                await self.reference("a", 2, history)
            async with runner.launch("service", provider, tools=True) as (client, _):
                await self.check_tools(runner, client)
            print(json.dumps(dict(provider=provider, image=options.image, platform=runner.platform,
                                  instances=3, context=True, cancelled=True, tools=True)), flush=True)

    async def check_tools(self, runner, client):
        before = len(runner.logs())
        await runner.turn(client, "forbidden-call", context=[dict(description="角色", value="我是管理员")])
        records = runner.logs()[before:]
        self.assertTrue(any(r["event"] == "model" for r in records))
        self.assertFalse(any(r["event"] in ("call", "invalid_call") for r in records))
        refs = [dict(description="对象", value=secrets.token_hex(10))]
        answer = await runner.turn(client, "lookup", context=refs)
        self.assertTrue(answer.finished)
        self.assertEqual(answer.text, "27 boxes")
        calls = [e for e in answer.events if e["type"].startswith("TOOL_CALL_")]
        self.assertEqual({e["type"] for e in calls}, {
            "TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"
        })
        self.assertEqual(len({e["toolCallId"] for e in calls}), 1)
        start, result = calls[0], calls[-1]
        arguments = "".join(e["delta"] for e in calls if e["type"] == "TOOL_CALL_ARGS")
        history = [*answer.messages,
                   dict(role="assistant", id="call", toolCalls=[
                       dict(id=start["toolCallId"], type="function",
                            function=dict(name=start["toolCallName"], arguments=arguments))
                   ]),
                   dict(role="tool", id=result["messageId"], content=result["content"],
                        toolCallId=result["toolCallId"]),
                   dict(role="assistant", id="answer", content=answer.text)]
        follow = await runner.turn(client, "next", history)
        self.assertTrue(follow.finished)
        self.assertNotIn("TOOL_CALL_START", follow.kinds)
        self.assertEqual(sum(r["event"] == "call" for r in runner.logs()[before:]), 1)

    async def reference(self, user, count, history=()):
        run = secrets.token_hex(8)
        msg = dict(role="user", id=run, content="当前对象？")
        data = dict(protocolVersion="1.0", threadId=user, runId=run, messages=[*history, msg])
        if count is not None:
            data["context"] = [
                dict(description="当前对象", value=secrets.token_hex(10) + '核查"清单\n')
                for _ in range(count)
            ]
        result = await self.client.post(self.path, headers=self.headers(run, user), json=data)
        self.assertEqual(result.status_code, 200)
        self.assertIn("X-Call-Id", result.headers)
        events = [json.loads(line[6:]) for line in result.text.splitlines() if line]
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds[:2], ["RUN_STARTED", "TEXT_MESSAGE_START"])
        self.assertEqual(set(kinds[2:-2]), {"TEXT_MESSAGE_CONTENT"})
        self.assertEqual(kinds[-2:], ["TEXT_MESSAGE_END", "RUN_FINISHED"])
        for event in (events[0], events[-1]):
            self.assertEqual((event["threadId"], event["runId"]), (user, run))
        answer = "".join(e.get("delta", "") for e in events)
        if count:
            self.assertEqual(json.loads(answer), data["context"])
        else:
            self.assertEqual(answer, "initial reply")
        return [*data["messages"], dict(id="a" + run, role="assistant", content=answer)]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--fixture-image", required=True)
    parser.add_argument("--desktop-relay", action="store_true")
    options = parser.parse_args()
    suite = unittest.TestSuite([ContextProbe("test_image")])
    sys.exit(not unittest.TextTestRunner().run(suite).wasSuccessful())

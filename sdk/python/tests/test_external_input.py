"""Public Task client and workload channel request shapes."""

import unittest
from unittest.mock import AsyncMock, Mock

from dios_sdk import TaskClient, ToolChannelClient


class ExternalInputClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_workload_has_no_reply_operation(self):
        channel = ToolChannelClient("fixture")
        channel.request = AsyncMock(return_value=None)
        self.assertIsNone(await channel.resume_context())
        channel.request.assert_awaited_once_with("input.context", {})
        await channel.ask("What?", call_id="call", history=[])
        channel.request.assert_awaited_with(
            "input.ask", dict(question="What?", call_id="call", history=[])
        )
        self.assertFalse(hasattr(channel, "reply"))

    def test_escaped_paths_and_reply_body(self):
        client = TaskClient("http://127.0.0.1", "fixture")
        client._request = Mock()
        client.pending_question("run/1")
        client._request.assert_called_once_with("/runs/run%2F1/question")
        client.reply(
            "run/1",
            "q/1",
            "answer",
            expected_version=1,
            idempotency_key="stable",
            operator="member",
        )
        client._request.assert_called_with(
            "/runs/run%2F1/questions/q%2F1/reply",
            method="POST",
            body=dict(
                answer="answer",
                expected_version=1,
                idempotency_key="stable",
                operator="member",
            ),
        )

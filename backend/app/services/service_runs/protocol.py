"""The text and tool subset of AG-UI 1.0 accepted by managed services."""

import json
import os
import re

import httpx

from ag_ui.core import Event, RunAgentInput
from fastapi import HTTPException, Request
from pydantic import TypeAdapter

EVENT = TypeAdapter(Event)
LIMIT = 1024 * 1024


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def valid_context(items):
    return isinstance(items, list) and all(
        isinstance(item, dict)
        and set(item) == {"description", "value"}
        and all(isinstance(value, str) for value in item.values())
        for item in items
    )


def check_image(data, image):
    # The opt-in is a deployment attestation tied to one immutable image.
    verified = os.environ.get("DIOS_SERVICE_CONTEXT_IMAGE", "")
    if image != verified or not re.fullmatch(r"sha256:[0-9a-f]{64}", verified):
        if data.get("context"):
            raise HTTPException(409, "SERVICE_CONTEXT_UNSUPPORTED")
        return
    # Match the exact httpx json= encoder used by upstream, including UTF-8.
    if len(httpx.Request("POST", "/", json=data).content) > 262144:
        raise HTTPException(413, "REQUEST_TOO_LARGE")


async def body(request: Request, *, cancel=False) -> dict:
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "application/json"
    ):
        raise HTTPException(415, "JSON_REQUIRED")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > LIMIT:
            raise HTTPException(413, "REQUEST_TOO_LARGE")
        raw.extend(chunk)
    try:
        data = json.loads(raw.decode(), object_pairs_hook=unique_fields)
        if not isinstance(data, dict) or not isinstance(data.get("threadId"), str):
            raise TypeError
        if cancel:
            if set(data) != {"threadId"}:
                raise ValueError
        else:
            RunAgentInput.model_validate(data)
            if (
                data.keys()
                - {
                    "protocolVersion",
                    "threadId",
                    "runId",
                    "messages",
                    "tools",
                    "state",
                    "context",
                    "forwardedProps",
                }
                or data.get("protocolVersion") != "1.0"
                or "runId" not in data
                or data.get("tools", []) != []
                or data.get("forwardedProps", {}) != {}
                or data.get("state", {}) != {}
                or not valid_context(data.get("context", []))
                or not data["messages"]
                or data["messages"][-1]["role"] != "user"
                or any(
                    m["role"] not in ("user", "assistant", "tool")
                    for m in data["messages"]
                )
            ):
                raise ValueError
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode()
        return data
    except (ValueError, TypeError, KeyError, RecursionError):
        raise HTTPException(400, "INVALID_SERVICE_REQUEST") from None


def encode(event):
    return (
        "data: " + json.dumps(event, allow_nan=False, separators=(",", ":")) + "\n\n"
    ).encode()


async def events(response):
    """Only dispatch complete UTF-8 SSE records. Ignore comments and control fields."""
    buffer = bytearray()
    data = []
    size = 0
    async for chunk in response.aiter_bytes():
        buffer.extend(chunk)
        while (index := buffer.find(b"\n")) >= 0:
            line = bytes(buffer[:index]).removesuffix(b"\r").decode()
            del buffer[: index + 1]
            size += index + 1
            if size > LIMIT:
                raise ValueError
            if not line:
                if data:
                    event = json.loads("\n".join(data), object_pairs_hook=unique_fields)
                    EVENT.validate_python(event, by_alias=True, by_name=False)
                    yield event
                    data = []
                size = 0
            elif line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
        if len(buffer) + size > LIMIT:
            raise ValueError
    if buffer or data:
        raise ValueError


class Sequence:
    def __init__(self, turn):
        self.ids = {"threadId": turn.thread_id, "runId": turn.run_id}
        self.started = False
        self.terminal = None
        self.messages = {}
        self.tools = {}

    def accept(self, event):
        kind = event["type"]
        if self.terminal or any(event.get(k, v) != v for k, v in self.ids.items()):
            raise ValueError
        if not self.started:
            if kind != "RUN_STARTED" or event.get("protocolVersion", "1.0") != "1.0":
                raise ValueError
            self.started = True
        elif kind == "RUN_ERROR":
            self.terminal = event
        elif kind == "RUN_FINISHED":
            outcome = event.get("outcome", {}).get("type", "success")
            if (
                outcome not in ("success", "cancelled")
                or event.get("outcome", {}).get("pendingToolCallIds")
                or (
                    outcome == "success"
                    and (
                        "open" in self.messages.values()
                        or any(v != "done" for v in self.tools.values())
                    )
                )
            ):
                raise ValueError
            self.terminal = event
        elif kind.startswith("TEXT_MESSAGE_"):
            self.advance(
                self.messages,
                event["messageId"],
                kind.removeprefix("TEXT_MESSAGE_"),
                {
                    "START": (None, "open"),
                    "CONTENT": ("open", "open"),
                    "END": ("open", "done"),
                },
            )
        elif kind.startswith("TOOL_CALL_"):
            self.advance(
                self.tools,
                event["toolCallId"],
                kind.removeprefix("TOOL_CALL_"),
                {
                    "START": (None, "open"),
                    "ARGS": ("open", "open"),
                    "END": ("open", "pending"),
                    "RESULT": ("pending", "done"),
                },
            )
        else:
            raise ValueError

    @staticmethod
    def advance(states, key, step, rules):
        before, after = rules[step]
        if not key or states.get(key) != before:
            raise ValueError
        states[key] = after

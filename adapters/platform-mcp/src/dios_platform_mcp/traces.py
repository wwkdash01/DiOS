"""Optional, read-only, single Task trace. Never expose raw Run detail or payloads."""

import asyncio
import json
import math
import re

import httpx

from .common import ID, Denied, tool

NAME = "dios_get_run_trace"
TOOL = tool(
    NAME,
    "Read measured phases for one authorized run. Waiting for a model does not identify its internal latency.",
    {"run_id": ID},
)
PHASES = {
    "run",
    "queue",
    "attempt",
    "claimed",
    "preparing",
    "creating_session",
    "waiting_model",
    "streaming",
    "validating",
    "authorization",
    "opa",
    "tool_approval",
    "mcp",
}
SOURCES = {"control", "runtime_ledger", "phase_report", "monotonic", "tool_ledger"}
STATES = {
    "queued",
    "executing",
    "succeeded",
    "failed",
    "cancelled",
    "cancelling",
    "completed",
    "paused",
    "waiting_input",
    "reconciliation_required",
    "result_unknown",
    "prepared",
    "awaiting_approval",
    "dispatched",
    "denied",
    "approved",
    "consumed",
    "pending",
    "invalidated",
    "expired",
    "observed",
    "open",
    "allow",
    "deny",
} | PHASES


def number(value):
    if value is not None and (
        type(value) not in (float, int) or not math.isfinite(value) or value < 0
    ):
        raise Denied("TRACE_MISMATCH")
    return value


def safe_id(value):
    if value is not None and (
        not isinstance(value, str) or not re.fullmatch(ID["pattern"], value)
    ):
        raise Denied("TRACE_MISMATCH")
    return value


def view(data, run_id, tools):
    if (
        data.get("mode") != "task"
        or data.get("run_id") != run_id
        or not 1 <= len(data["spans"]) <= 256
    ):
        raise Denied("TRACE_MISMATCH")
    rows = []
    for index, row in enumerate(data["spans"]):
        phase, source = row["phase"], row["source"]
        if (
            phase not in PHASES
            or source not in SOURCES
            or row["id"] != str(index)
            or (index == 0 and (phase != "run" or row["parent_id"] is not None))
            or (index and row["parent_id"] not in {x["id"] for x in rows})
        ):
            raise Denied("TRACE_MISMATCH")
        if not tools and (
            phase in ("mcp", "tool_approval")
            or source == "tool_ledger"
            or row.get("invocation_id")
            or row.get("tool_id")
        ):
            raise Denied("TRACE_PERMISSIONS_CHANGED")
        item = {
            "id": row["id"],
            "parent_id": row["parent_id"],
            "phase": phase,
            "source": source,
            "state": row["state"] if row["state"] in STATES else "unknown",
            "start_ms": number(row["start_ms"]),
            "duration_ms": number(row["duration_ms"]),
            "attempt_id": safe_id(row.get("attempt_id")),
        }
        if tools and source == "tool_ledger":
            item.update(
                tool_id=safe_id(row["tool_id"]),
                invocation_id=safe_id(row["invocation_id"]),
            )
        rows.append(item)
    return {
        "run_id": run_id,
        "state": rows[0]["state"],
        "duration_ms": rows[0]["duration_ms"],
        "spans": rows,
        "truncated": data["truncated"] is True,
        "unknown": ["model", "model_queue", "model_first_token"],
    }


async def execute(binding, client, args, check):
    url, _, token = binding
    run_id = safe_id(args["run_id"])
    async with (
        httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=10) as http,
        http.stream(
            "GET",
            url.rstrip("/") + "/api/os/runtime/runs/" + run_id + "/trace",
            headers={"Authorization": "Bearer " + token},
        ) as response,
    ):
        if not response.is_success:
            raise Denied("TRACE_NOT_VISIBLE", response.status_code)
        raw = bytearray()
        async for chunk in response.aiter_bytes():
            raw.extend(chunk)
            if len(raw) > 512 * 1024:
                raise Denied("TRACE_MISMATCH")
    check()
    # Object-level read grants can be revoked without a profile revision.
    current = await asyncio.to_thread(client.get, run_id)
    if current.get("id") != run_id or "run.read" not in current["access"]:
        raise Denied("TRACE_NOT_VISIBLE")
    return view(json.loads(raw), run_id, "tool.read" in current["access"])

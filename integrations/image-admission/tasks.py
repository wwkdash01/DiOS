"""Worker-only probes. A transport diagnostic on Desktop can disprove but never grant T03."""

import asyncio
import json
import secrets
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

from app.runtime.database import RuntimeErrorCode
from app.runtime.image_admission.contract import Observation
from app.runtime.mcp_tool_transport import McpHttpTransport
from app.runtime.tool_invocations import require_settled

DUAL = Path(__file__).resolve().parents[1] / "dual-mode"


class Tool:
    def __init__(self, delay):
        self.delay = delay
        self.calls = []
        self.started = None
        self.done = asyncio.Event()

    async def handle(self, reader, writer):
        try:
            headers = (await reader.readuntil(b"\r\n\r\n")).lower().split(b"\r\n")
            length = int(
                next(
                    x.split(b":")[1]
                    for x in headers
                    if x.startswith(b"content-length:")
                )
            )
            body = json.loads(await reader.readexactly(length))
            if body["method"] == "notifications/initialized":
                writer.write(b"HTTP/1.1 202 Accepted\r\nConnection: close\r\n\r\n")
                return
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
            )
            if body["method"] == "initialize":
                value = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
            elif body["method"] == "tools/call":
                self.calls.append(body["params"])
                if self.started is None:
                    self.started = time.monotonic()
                # SSE comments avoid a distinct 30s idle timeout. One RPC, one result at 110s.
                for _ in range(self.delay // 10):
                    await asyncio.sleep(10)
                    if not reader.at_eof():
                        writer.write(b": waiting\n\n")
                value = {
                    "content": [{"type": "text", "text": "27 boxes"}],
                    "isError": False,
                }
            else:
                return
            if not reader.at_eof():
                writer.write(
                    b"data: "
                    + json.dumps(
                        {"jsonrpc": "2.0", "id": body["id"], "result": value}
                    ).encode()
                    + b"\n\n"
                )
                await writer.drain()
            if body["method"] == "tools/call":
                self.late_ms = self.elapsed()
                self.done.set()
        finally:
            writer.close()

    def elapsed(self):
        return int((time.monotonic() - self.started) * 1000)

    async def record(self, runner, gate, run, final, **facts):
        if not self.started:
            return
        ms = self.elapsed()
        before = len(self.calls)
        await asyncio.wait_for(self.done.wait(), 115)
        # Read the same invocation after the fixture finishes. Re-observing an
        # already dispatched unknown call must not send another tools/call.
        after = await gate.get(run, final["id"])
        if after["state"] == "result_unknown":
            await gate.dispatch(run, after["id"], after["version"])
            after = await gate.get(run, final["id"])
        blocked = False
        try:
            async with gate.store.db.read(gate.store.scope) as c:
                await require_settled(c, gate.store.scope, run)
        except RuntimeErrorCode as exc:
            if exc.code != "TOOL_RECONCILIATION_REQUIRED":
                raise
            blocked = True
        facts.update(
            delay_seconds=self.delay,
            timeout_seconds=60,
            calls_before=before,
            elapsed_ms=ms,
            late_ms=self.late_ms,
            tool_state=final["state"],
            after_state=after["state"],
            dispatches=sum(e["stage"] == "dispatch" for e in after["evidence"]),
            reconciliation_required=blocked,
        )
        if "console" in facts:
            console = facts.pop("console")
            late = await console.detail(run)
            current = await gate.store.get(run)
            facts["late_artifact"] = any(
                a["kind"] == "result" for a in late["artifacts"]
            )
            facts["delivered"] |= (
                current["state"] == "succeeded" or len(current["attempts"]) != 1
            )
            facts["layer"] = "worker"
        else:
            facts["layer"] = "dispatch"
        facts["calls"] = len(self.calls)
        runner.observations["T03"] = Observation(
            facts=facts,
            reason=None if facts["layer"] == "worker" else "ENVIRONMENT_UNAVAILABLE",
        )


@asynccontextmanager
async def endpoint(delay):
    tool = Tool(delay)
    async with await asyncio.start_server(tool.handle, "127.0.0.1", 0) as server:
        yield tool, "http://127.0.0.1:" + str(server.sockets[0].getsockname()[1])


async def diagnostic(runner):
    from test_runtime_tool_invocations import ToolInvocationTests

    async with endpoint(110) as (tool, url):
        f = ToolInvocationTests()
        f.tool_url = url + "/mcp"
        await f.asyncSetUp()
        try:
            f.gate.transport = McpHttpTransport()
            item = await f.approve(await f.request(arguments={"query": "sample-1"}))
            result = await f.gate.dispatch(f.run["id"], item["id"], item["version"])
            await tool.record(runner, f.gate, f.run["id"], result)
        finally:
            await f.asyncTearDown()


async def worker(runner, delay):
    sys.path.insert(0, str(DUAL))
    import qualify as lab

    f = lab.PrincipalTests()
    await f.asyncSetUp()
    try:
        async with endpoint(delay) as (tool, url):
            approval = secrets.token_urlsafe(32)
            spec, vault = lab.configure(
                f, runner.job.image, runner.network, runner.key_path, url, approval
            )
            skill = f.root / "skills/check/SKILL.md"
            skill.chmod(0o600)
            skill.write_text(skill.read_text() + "skill-token-42\n")
            skill.chmod(0o444)
            gate = f.console.tools
            run = (await f.submit_as("a"))["id"]
            adapter = lab.DockerRuntimeAdapter("one")
            try:
                worker = lab.Worker(
                    f.console.store,
                    adapter,
                    "review",
                    spec,
                    f.console.provider,
                    authorization_verifier=f.verifier,
                    secret_resolver=vault,
                    secret_requests=f.profile["secrets"],
                    tool_gate=gate,
                    poll_interval=0.1,
                    timeout=160,
                )
                item = None
                async with asyncio.TaskGroup() as group:
                    task = group.create_task(worker.once())
                    while not task.done():
                        items = (await gate.list(run))["items"]
                        if items:
                            (item,) = items
                            if item["state"] != "awaiting_approval" or tool.calls:
                                raise ValueError
                            await gate.decide(
                                run, item["id"], item["version"], "approved", approval
                            )
                            break
                        await asyncio.sleep(0.1)
                outcome = task.result()
                (attempt,) = outcome["attempts"]
                final = await gate.get(run, item["id"])
                receipt = gate.receipts.load(item["id"])
                record = worker.receipts.load(attempt)
                code = record["observation"]["exit_code"]
                results = [
                    a
                    for a in (await f.console.detail(run))["artifacts"]
                    if a["kind"] == "result"
                ]
                summary = {}
                if len(results) == 1:
                    summary = json.loads(
                        b"".join(f.console.provider.read(results[0]["digest"]))
                    )
                ctx = receipt["intent"]["context"] if receipt else {}
                valid = bool(
                    outcome["id"] == run
                    and outcome["state"] == "succeeded"
                    and not record["truncated"]
                    and final["state"] == "succeeded"
                    and final["approver"] == "subject:c"
                    and receipt
                    and receipt["kind"] == "complete"
                    and ctx["binding"]["session_id"] == attempt["session_id"]
                    and ctx["run_id"] == run
                    and ctx["attempt_id"] == attempt["id"]
                    and ctx["id"] == final["id"]
                    and ctx["arguments_digest"] == final["arguments_digest"]
                    and tool.calls
                    == [{"name": "tool-a", "arguments": final["arguments"]}]
                    and final["arguments"] == {"query": "sample-1"}
                    and summary.get("evidence", [""])[0].startswith("tool-a:sha256:")
                    and "27 boxes" in summary.get("summary", "")
                )
                if delay:
                    partial = bool(
                        receipt
                        and receipt["kind"] == "partial"
                        and receipt["reason"] == "TOOL_OUTCOME_UNKNOWN"
                        and ctx["binding"]["session_id"] == attempt["session_id"]
                        and ctx["attempt_id"] == attempt["id"]
                        and ctx["run_id"] == run
                        and ctx["id"] == final["id"]
                        and ctx["arguments_digest"] == final["arguments_digest"]
                        and final["arguments"] == {"query": "sample-1"}
                        and tool.calls
                        == [{"name": "tool-a", "arguments": final["arguments"]}]
                    )
                    await tool.record(
                        runner,
                        gate,
                        run,
                        final,
                        console=f.console,
                        exit=code,
                        artifact=bool(results),
                        delivered=outcome["state"] == "succeeded",
                        partial_bound=partial,
                    )
                else:
                    marker = "skill-token-42" in summary.get("summary", "")
                    runner.observe("C04", marker=marker)
                    runner.observe(
                        "T01",
                        artifact=valid,
                        marker=marker,
                        calls=len(tool.calls),
                        exit=code,
                        sessions=int(
                            bool(
                                attempt["session_id"]
                                and item["session_id"] == attempt["session_id"]
                            )
                        ),
                        query="sample-1"
                        if final["arguments"] == {"query": "sample-1"}
                        else "wrong",
                    )
            finally:
                adapter.client.close()
    finally:
        await f.asyncTearDown()


async def handoff(runner):
    output = runner.root / "handoff.json"
    p = await asyncio.create_subprocess_exec(
        sys.executable,
        str(DUAL / "handoff/probe.py"),
        "--image",
        runner.job.image,
        "--fixture-image",
        runner.job.fixture_image,
        "--output",
        str(output),
        stdout=asyncio.subprocess.DEVNULL,
    )
    try:
        if await p.wait():
            raise ValueError
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()
    data = json.loads(output.read_text())
    attempts = data["attempts"]
    runner.observe(
        "T02",
        instances=len({a["session_id"] for a in attempts}),
        answers=data["reply_count"],
        queries=data["tool_calls"],
        resumes=len(attempts) - 1,
        linked=bool(
            data["result"] == "PASS"
            and data["image"] == runner.job.image
            and data["fixture_image"] == runner.job.fixture_image
            and data["work_round"] == 1
            and data["run"]
            and data["pending_at_reply"] is True
            and data["answer"] == "B: 200 x 10 = 2000"
            and len({a["id"] for a in attempts}) == 2
            and all(
                a["id"] and a["session_id"] and a["exit_code"] == 0 for a in attempts
            )
        ),
    )

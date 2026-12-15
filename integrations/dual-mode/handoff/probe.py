"""Opt-in Linux qualification of a live tool across an employee question."""

import argparse
import asyncio
import json
import secrets
import sys
from contextlib import ExitStack
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import qualify as lab

check, post = lab.check, lab.post


async def scenario(f, worker, client, runtime, approval, called, release, calls):
    dep = (await post(client, "/departments", {"name": "Test"}))["id"]
    owner = await post(client, "/members", dict(name="Tester", department_id=dep))
    employee = await post(client, "/employees", dict(
        key="comparison", name="Comparison", department_id=dep,
        owner_id=owner["id"], template="assistant", account="a"))
    base = "/employees/" + employee["id"]
    trial = await post(client, base + "/trial", dict(
        work_type="review", sample="first-item", goal="Trial sample", key="trial"))
    done = await worker.once()
    check(done["id"] == trial["run_id"] and done["state"] == "succeeded", "Trial failed")
    await post(client, base + "/publish", {"expected_version": 1})
    row = (await post(client, "/work-items", dict(
        key="compare", title="Compare", goal="Compare offers", department_id=dep,
        work_type="review", sample="first-item", completion="manual")))["work_item"]
    path = "/work-items/" + row["id"]
    row = (await post(client, path + "/assign", dict(
        expected_version=row["version"], employee=employee["id"])))["work_item"]
    row = (await post(client, path + "/dispatch", dict(expected_version=row["version"])))["work_item"]
    run = row["run_id"]
    f.directory["principals"]["c"]["objects"][run] = ["run.read", "tool.read", "tool.approve"]
    f.save()
    gate = f.console.tools
    first = asyncio.create_task(worker.once())
    try:
        async with asyncio.timeout(45):
            while not first.done():
                items = (await gate.list(run))["items"]
                if items:
                    item, = items
                    check(item["state"] == "awaiting_approval" and not calls, "Unapproved call")
                    await lab.decide(client, runtime, f, approval, item, None, "approved")
                    break
                await asyncio.sleep(0.1)
            else:
                outcome = await first
                raise AssertionError("Missing request: " + str(outcome["attempts"][-1]["error"]))
        await asyncio.wait_for(called.wait(), 15)
        paused = await asyncio.wait_for(asyncio.shield(first), 12)
        check(paused["state"] == "waiting_input", "Worker did not persist the question")
        check(len(paused["attempts"]) == 1, "Wrong initial attempt count")
        pending = await gate.get(run, item["id"])
        check(pending["state"] == "dispatched", "Tool did not remain in flight")
        query = "/questions?status=open&work_id=" + row["id"]
        listing = await client.get(query)
        listing.raise_for_status()
        question, = listing.json()["items"]
        check(question["can_reply"] and question["round_number"] == 1
              and question["prompt"] == "How many units?", "Wrong question")
        target = path + "/questions/" + question["question_id"] + "/reply"
        body = dict(key="one", round_number=1, expected_version=question["work_version"], answer="200")
        receipt = await post(client, target, body)
        check(receipt == await post(client, target, body), "Reply was not idempotent")
        check(receipt["runtime_state"] == "waiting_input", "Resumed with unknown tool result")
        check((await f.console.store.get(run))["state"] == "waiting_input", "Premature execution")
    finally:
        release.set()
        if not first.done():
            await asyncio.wait_for(first, 30)

    async with asyncio.timeout(20):
        while (await gate.get(run, item["id"]))["state"] != "succeeded":
            await asyncio.sleep(0.15)
    check(gate.receipts.load(item["id"])["kind"] == "complete", "Missing late receipt")
    await client.get("/questions?status=answered&work_id=" + row["id"])
    final = await worker.once()
    check(final and final["id"] == run and final["state"] == "succeeded", "Resume failed")
    attempts = []
    for part in final["attempts"]:
        record = worker.receipts.load(part)
        check(record and not record["truncated"], "Bad exit receipt")
        attempts.append(dict(id=part["id"], session_id=part["session_id"],
                             exit_code=record["observation"]["exit_code"]))
    check(len(attempts) == 2 and all(a["exit_code"] == 0 for a in attempts), "Wrong exit count")
    for field in ("session_id", "id"):
        check(all(a[field] for a in attempts) and len({a[field] for a in attempts}) == 2, "Identity reused")
    check(calls == [{"query": "sample-1"}], "Repeated or malformed call")
    result, = [a for a in (await f.console.detail(run))["artifacts"] if a["kind"] == "result"]
    answer = json.loads(b"".join(f.console.provider.read(result["digest"])))["summary"]
    check(answer == "B: 200 x 10 = 2000", "Wrong answer")
    work = await post(client, path + "/refresh", dict(expected_version=receipt["work_version"]))
    check(work["work_item"]["state"] == "awaiting_confirmation", "Manual review lost")
    detail = (await client.get(path)).json()
    count = sum(e["kind"] == "question_answered" for e in detail["events"])
    check(detail["work_item"]["run_id"] == run and len(detail["rounds"]) == 1 and count == 1,
          "Unexpected redispatch or decision")
    return dict(work_id=row["id"], work_round=1, work_state="awaiting_confirmation",
                run=run, attempts=attempts, tool_calls=len(calls), invocation=item["id"],
                question=question["question_id"], reply_count=count, answer=answer,
                pending_at_reply=True, receipt_digest=lab.digest(gate.receipts.load(item["id"])))


async def main(image, fixture_image=None):
    check(sys.platform.startswith("linux"), "Linux required")
    f = lab.PrincipalTests()
    await f.asyncSetUp()
    called, release = asyncio.Event(), asyncio.Event()

    async def reply():
        called.set()
        await asyncio.wait_for(release.wait(), 23)
        return "A=12 B=10 C=11"

    try:
        with ExitStack() as cleanup:
            adapter = lab.DockerRuntimeAdapter("one")
            cleanup.callback(adapter.client.close)
            check(adapter.client.api.base_url == "http+docker://localhost", "Local Docker daemon required")
            check(adapter.client.images.get(image).id == image, "Expected full immutable image ID")
            fixture_image = fixture_image or image
            check(adapter.client.images.get(fixture_image).id == fixture_image, "Expected full fixture ID")
            group, key = lab.model_service(cleanup, adapter.client, fixture_image, f.root, script=HERE / "model.py")
            calls = []
            operator, approval, reader = (secrets.token_urlsafe(32) for _ in range(3))
            mcp = await lab.serve(lab.mcp_service(calls, respond=reply))
            spec, vault = lab.configure(f, image, group, key, mcp, approval, external_input=True)
            f.app.include_router(lab.application_contracts.router, prefix="/api/os")
            runtime = await lab.serve(f.app)
            application = await lab.application(f, runtime, approval, spec, operator, reader)
            worker = lab.Worker(
                f.console.store, adapter, "review", spec, f.console.provider, authorization_verifier=f.verifier,
                secret_resolver=vault, secret_requests=f.profile["secrets"], tool_gate=f.console.tools,
                poll_interval=0.1, timeout=150)
            async with httpx.AsyncClient(base_url=application + "/api/v1", trust_env=False, timeout=15,
                                         headers={"Authorization": "Bearer " + operator}) as client:
                report = await scenario(f, worker, client, runtime, approval, called, release, calls)
            return dict(result="PASS", image=image, fixture_image=fixture_image, profile_digest=spec.fingerprint(), **report)
    finally:
        for server, task, sock in reversed(lab.servers):
            server.should_exit = True
            await asyncio.wait_for(task, 5)
            sock.close()
        await f.asyncTearDown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--fixture-image")
    options = parser.parse_args()
    result = asyncio.run(main(options.image, options.fixture_image))
    with options.output.open("x", encoding="utf8") as out:
        out.write(json.dumps(result, indent=2) + "\n")
    print(result["result"])

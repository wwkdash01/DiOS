"""Native Task qualification using the installed No.N1 packages and real DiOS Worker."""

import argparse
import asyncio
from contextlib import ExitStack
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import secrets
import sys

import httpx
from fastapi import FastAPI, Request, Response

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "integrations/non1"), str(ROOT / "backend"), str(ROOT / "backend/tests")]
from qualify_human_approval import secret, serve, servers
from test_runtime_principals import PrincipalTests
from test_registry import sample
from app.api.os import application_contracts
from app.runtime.docker_adapter import DockerRuntimeAdapter
from app.runtime.mcp_tool_transport import McpHttpTransport
from app.runtime.secret_provider import FileSecretMounts
from app.runtime.store import digest, encoded
from app.runtime.tool_catalog import FileApprovers, FileToolCatalog
from app.runtime.tool_invocations import ToolInvocations
from app.runtime.worker import Worker, read_profile
from dios_workforce.service import create_app
from verify import validate


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def dump(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def model_service(stack, client, image, root, *, script=HERE / "model.py"):
    group = "dual-" + secrets.token_hex(6)
    network = client.networks.create(group, internal=True, check_duplicate=False)
    stack.callback(network.remove)
    config_path = root / "model_key"
    config_path.write_text(secrets.token_hex(24))
    config_path.chmod(0o444)
    server = client.containers.run(
        image, ["python", "-c", script.read_text()], name=group, network=group,
        volumes={str(config_path): {"bind": "/run/secrets/model_key", "mode": "ro"}},
        detach=True, user="10001:10001", read_only=True, cap_drop=["ALL"],
        security_opt=["no-new-privileges:true"], use_config_proxy=False,
    )
    stack.callback(server.remove, force=True)
    return group, config_path


def mcp_service(calls, *, respond=None):
    app = FastAPI()

    @app.post("/mcp")
    async def rpc(request: Request):
        body = await request.json()
        if body["method"] == "notifications/initialized":
            return Response(status_code=202)
        if body["method"] == "initialize":
            value = dict(protocolVersion="2025-06-18", capabilities={"tools": {}},
                         serverInfo={"name": "sample", "version": "1"})
        elif body["method"] == "tools/call":
            params = body["params"]
            check(params["name"] == "tool-a", "Unexpected tool")
            calls.append(params["arguments"])
            text = await respond() if respond else params["arguments"]["query"] + ": OK"
            value = {"content": [{"type": "text", "text": text}],
                     "isError": False}
        else:
            return Response(status_code=400)
        return {"jsonrpc": "2.0", "id": body["id"], "result": value}

    return app


def configure(f, image, group, key, mcp, approval, *, external_input=False):
    root = f.root
    config = root / "agent.json"
    dump(config, dict(provider="openai", model="demo", base_url=f"http://{group}:8080/v1",
                      tools=["tool-a"], skills=["check"]))
    skills = root / "skills"
    (skills / "check").mkdir(parents=True)
    (skills / "check/SKILL.md").write_text(
        "---\nname: check\ndescription: Check a sample\n---\nCheck the sample using tool-a.\n")
    # The non-root workload must be able to read only these selected bind sources.
    config.chmod(0o444)
    skills.chmod(0o755)
    (skills / "check").chmod(0o755)
    (skills / "check/SKILL.md").chmod(0o444)
    ref = dict(ref="model/demo", version="v1", target="/run/secrets/model_key")
    vault = root / "vault.json"
    dump(vault, dict(version=1, secrets={ref["ref"]: dict(
        scope="one", profiles=["review"], version="v1", state="active", path=str(key),
        sha256=sha(key.read_bytes()))}))
    vault.chmod(0o600)
    launch = dict(image=image, command=["python", "-m", "dual_agent", "task"],
                  user="10001:10001", network=group, working_dir="/app", memory_bytes=1024**3,
                  mounts=[dict(source=str(config), target="/opt/dios/agent.json", read_only=True),
                          dict(source=str(skills), target="/opt/dios/skills", read_only=True)])
    f.profile.update(launch=launch, secrets=[ref],
                     tool_channel=dict(tools={"tool-a": "tool-a"}, worker_secret_refs=[ref["ref"]]))
    if external_input:
        f.profile["tool_channel"]["external_input"] = {"timeout_seconds": 300}
        f.directory["principals"]["a"]["profiles"]["review"]["actions"].append("run.reply")
    path = f.profiles / "review.json"
    dump(path, f.profile)
    _, spec = read_profile(path)
    registration = dict(transport="mcp-http", url=mcp + "/mcp", name="tool-a", approval_required=True,
                        input_schema=dict(type="object", properties={"query": {"type": "string"}},
                                          required=["query"], additionalProperties=False),
                        result_schema=dict(type="object", required=["content"]))
    grant = dict(action="sample.check", resource_kind="mcp_tool", resource_id="review/tool-a",
                 resource_version=digest(registration), constraint_revision="test-policy")
    catalog = root / "tools.json"
    dump(catalog, dict(version=1, tools={"tool-a": dict(registration, enabled=True, permission=grant)}))
    approvers = root / "approvers.json"
    dump(approvers, dict(version=1, approvers=[dict(enabled=True, subject="subject:c", scopes=["one"],
                                                    tools=["tool-a"], token_sha256=sha(approval.encode()))]))
    policy = f.policy.configuration()
    profile = policy["profiles"]["review"]
    profile.update(profile_digest=spec.fingerprint(), secret_refs=[ref])
    for layer in profile["permissions"].values():
        for item in layer:
            item["resource_version"] = spec.fingerprint()
        layer.append(grant)
    dump(f.policy.path, policy)
    f.directory["principals"]["a"]["profiles"]["review"]["permissions"] = profile["permissions"]["caller"]
    f.save()
    f.console.tools = ToolInvocations(f.console.store, f.policy, FileToolCatalog(catalog),
                                      f.console.provider, McpHttpTransport(), FileApprovers(approvers))
    return spec, FileSecretMounts(vault, "one")


async def application(f, runtime, approval, spec, operator, reader):
    root = f.root
    config = dict(state_dir=str(root / "workforce"), organization="Synthetic", templates={
        "assistant": sample(spec.fingerprint())}, accounts={
        k: dict(base_url=runtime, token_file=secret(root / (k + ".token"), f.tokens[k])) for k in ("a", "c")},
        operators=[
            dict(id="reviewer", role="admin", token_file=secret(root / "operator.token", operator),
                 runtime_approval=dict(account="c", token_file=secret(root / "approval.token", approval))),
            dict(id="reader", role="reader", token_file=secret(root / "reader.token", reader))])
    return await serve(create_app(config))


async def post(client, path, body, expected=200, **kwargs):
    response = await client.post(path, json=body, **kwargs)
    check(response.status_code == expected, f"{path}: HTTP {response.status_code}, expected {expected}")
    return response.json()


async def decide(client, runtime, f, approval, item, work, decision):
    run = item["run_id"]
    path = f"/api/os/runtime/runs/{run}/tools/{item['id']}/approval"
    payload = dict(expected_version=item["version"], decision=decision, reason="Synthetic decision")
    async with httpx.AsyncClient(base_url=runtime, trust_env=False) as direct:
        def headers(key):
            return {"Authorization": "Bearer " + f.tokens[key], "X-DiOS-Approver-Token": approval}
        blocked = await direct.post(path, headers=headers("a"), json=payload)
        check(blocked.status_code in (403, 404), "Employee self-approval was not rejected")
        if work is None:
            await post(direct, path, payload, headers=headers("c"))
        else:
            path = f"/work-items/{work['id']}/approvals"
            observed = await post(client, path + "/refresh",
                                  dict(expected_version=work["version"], invocation_id=item["id"]))
            view = next(v for v in observed["approvals"] if v["id"] == item["id"])
            decision_body = dict(payload, expected_version=work["version"], round_number=work["round_number"],
                                 invocation_version=view["version"], attempt_id=view["attempt_id"],
                                 session_id=view["session_id"], arguments_digest=view["arguments_digest"])
            url = path + "/" + item["id"] + "/decision"
            await post(client, url, dict(decision_body, session_id="wrong-session"), 409)
            await post(client, url, dict(decision_body, arguments_digest="changed"), 409)
            await post(client, url, decision_body)
    return blocked.status_code


async def execute(f, worker, client, runtime, approval, calls, run, work=None, *, deny=False):
    print("Run", run, "decision", "deny" if deny else "approve", flush=True)
    f.directory["principals"]["c"]["objects"][run] = ["run.read", "artifact.read", "tool.read", "tool.approve"]
    f.save()
    gate = f.console.tools
    before = len(calls)
    task = asyncio.create_task(worker.once())
    try:
        while not task.done():
            items = (await gate.list(run))["items"]
            if items:
                item, = items
                check(item["state"] == "awaiting_approval" and len(calls) == before, "Executed before approval")
                blocked = await decide(client, runtime, f, approval, item, work, "denied" if deny else "approved")
                break
            await asyncio.sleep(.1)
        else:
            failed = await task
            raise AssertionError(f"Worker ended before approval: {failed['state']} "
                                 f"{[a.get('error') for a in failed.get('attempts', [])]}")
    finally:
        if not task.done() and sys.exc_info()[0] is not None:
            current = await f.console.store.get(run)
            await f.console.store.revoke(run, current["version"])
        outcome = await task
    check(outcome["id"] == run and len(outcome["attempts"]) == 1, "Unexpected run or retry")
    attempt = outcome["attempts"][0]
    check(attempt["process_id"] > 0 and attempt["session_id"] == item["session_id"], "Missing execution")
    check(attempt["id"] == item["attempt_id"] and outcome["input"]["principal"]["subject"] == "subject:a",
          "Attempt or caller changed")
    final = await gate.get(run, item["id"])
    receipt = gate.receipts.load(item["id"])
    summary = dict(run=run, state=outcome["state"], attempt=attempt["id"], session=attempt["session_id"],
                   process_id=attempt["process_id"], authorization_digest=digest(outcome["input"]["work_authorization_ref"]),
                   self_approval_http=blocked, tool={k: final[k] for k in (
                       "id", "state", "tool_id", "approval_state", "approver", "arguments", "arguments_digest",
                       "receipt_available", "result_object_ref")})
    exit_receipt = worker.receipts.load(attempt)
    check(exit_receipt and not exit_receipt["truncated"], "Missing or truncated exit evidence")
    summary["exit_code"] = exit_receipt["observation"]["exit_code"]
    output = b"".join(f.console.provider.read(exit_receipt["stdout"]))
    frames = [json.loads(line) for line in output.splitlines()]
    check(b"".join(encoded(frame) + b"\n" for frame in frames) == output, "Noncanonical JSONL")
    summary["frames"] = frames
    if work is not None:
        summary["wrong_session_http"] = 409
        summary["wrong_arguments_http"] = 409
    artifacts = (await f.console.detail(run))["artifacts"]
    summary["artifacts"] = [{k: a[k] for k in ("id", "kind", "digest", "size")} for a in artifacts]
    results = [a for a in artifacts if a["kind"] == "result"]
    if deny:
        check(outcome["state"] == "failed" and not results and not receipt and final["state"] == "denied"
              and len(calls) == before, "Denied invocation produced output or side effects")
        summary["failure"] = attempt["error"]["code"]
    else:
        check(outcome["state"] == "succeeded" and len(results) == 1, f"Missing result: {attempt['error']}")
        check(final["state"] == "succeeded" and final["approver"] == "subject:c" and receipt
              and receipt["kind"] == "complete" and calls[before:] == [final["arguments"]], "Missing tool proof")
        context = receipt["intent"]["context"]
        check(context["id"] == final["id"] and context["arguments_digest"] == final["arguments_digest"]
              and context["binding"]["session_id"] == attempt["session_id"]
              and context["binding"]["authorization_ref"] == outcome["input"]["work_authorization_ref"]
              and context["run_id"] == run and context["attempt_id"] == attempt["id"], "Tool receipt mismatch")
        summary["receipt_digest"] = digest(receipt)
        summary["tool_output_digest"] = receipt["output"]["key"]
        summary["result"] = json.loads(b"".join(f.console.provider.read(results[0]["digest"])))
        check(summary["result"]["evidence"][0].startswith("tool-a:sha256:"), "Missing tool evidence")
    return summary


async def scenario(f, worker, client, runtime, approval, reader, report, calls):
    department = await post(client, "/departments", {"name": "Test"})
    dep = department["id"]
    owner = await post(client, "/members", dict(name="Owner", department_id=dep))
    employee = await post(client, "/employees", dict(key="P037", name="P037", department_id=dep,
                          owner_id=owner["id"], template="assistant", account="a"))
    base = "/employees/" + employee["id"]
    report.update(employee=employee["id"], principal="subject:a", operator="reviewer")
    trial = await post(client, base + "/trial", dict(work_type="review", sample="first-item",
                                                     goal="Trial sample-1", key="trial"))
    report["trial"] = await execute(f, worker, client, runtime, approval, calls, trial["run_id"])
    active = await post(client, base + "/publish", {"expected_version": 1})
    check(active["state"] == "active", "Trial did not enable publication")
    report["publication"] = active["state"]
    for key in ("manual", "deny"):
        initial = await post(client, "/work-items", dict(key=key, title="Check sample-1", goal="Check sample-1",
                             department_id=dep, work_type="review", sample="first-item", completion="manual"))
        row = initial["work_item"]
        path = "/work-items/" + row["id"]
        record = report[key] = dict(work_id=row["id"], rounds=[])

        async def step(action, **fields):
            nonlocal row
            detail = await post(client, path + "/" + action, dict(expected_version=row["version"], **fields))
            row = detail["work_item"]
            return detail

        await step("assign", employee=employee["id"])
        await post(client, path + "/dispatch", dict(expected_version=row["version"]), 403,
                   headers={"Authorization": "Bearer " + reader})
        check((await client.get(path)).json()["work_item"] == row, "Reader changed assignment")
        record["reader_dispatch_http"] = 403
        for number in ([1, 2] if key == "manual" else [1]):
            if number == 2:
                await step("rework", key="second", goal="Include source for sample-1")
            await step("dispatch")
            result = await execute(f, worker, client, runtime, approval, calls, row["run_id"], row, deny=key == "deny")
            record["rounds"].append(result)
            await step("refresh")
            if key == "deny":
                check(row["state"] == "execution_failed" and row["decision"] is None, "Denied task was accepted")
            else:
                check(row["state"] == "awaiting_confirmation", "Manual review bypassed")
                await step("confirm", decision="reject" if number == 1 else "accept",
                           note="Add source" if number == 1 else "Source checked")
            result.update(number=row["round_number"], decision=row["decision"], work_state=row["state"])
        if key == "manual":
            history = (await client.get(path)).json()["rounds"]
            first, second = record["rounds"]
            check([r["decision"]["decision"] for r in history] == ["reject", "accept"], "Lost review history")
            check([r["run_id"] for r in history] == [first["run"], second["run"]], "Wrong round binding")
            check(all(first[k] != second[k] for k in ("run", "attempt", "session", "authorization_digest",
                                                      "receipt_digest", "result")), "Reused execution evidence")
            check("source-1" not in first["result"]["summary"] and "source-1" in second["result"]["summary"],
                  "Source not added in second round")


async def main(image, output):
    check(sys.platform.startswith("linux"), "Linux Worker required")
    output.mkdir(parents=True, exist_ok=False)
    f = PrincipalTests()
    await f.asyncSetUp()
    report = dict(result="FAIL", python=sys.version.split()[0],
                  channel_source_sha256=sha((ROOT / "backend/app/runtime/worker_tool_channel.py").read_bytes()),
                  packages={k: version(k) for k in ("dios-sdk", "dios-workforce-registry")})
    try:
        with ExitStack() as stack:
            adapter = DockerRuntimeAdapter("one")
            stack.callback(adapter.client.close)
            check(adapter.client.api.base_url == "http+docker://localhost", "Local Docker daemon required")
            resolved = adapter.client.images.get(image)
            report.update(image=resolved.id, architecture=resolved.attrs["Architecture"])
            group, key = model_service(stack, adapter.client, resolved.id, f.root)
            calls = []
            operator, approval, reader = (secrets.token_urlsafe(32) for _ in range(3))
            mcp = await serve(mcp_service(calls))
            spec, vault = configure(f, resolved.id, group, key, mcp, approval)
            report["profile_digest"] = spec.fingerprint()
            f.app.include_router(application_contracts.router, prefix="/api/os")
            runtime = await serve(f.app)
            app = await application(f, runtime, approval, spec, operator, reader)
            worker = Worker(f.console.store, adapter, "review", spec, f.console.provider,
                            authorization_verifier=f.verifier, secret_resolver=vault, secret_requests=f.profile["secrets"],
                            tool_gate=f.console.tools, poll_interval=.1, timeout=150)
            async with httpx.AsyncClient(base_url=app + "/api/v1", headers={"Authorization": "Bearer " + operator},
                                         trust_env=False, timeout=30) as client:
                await scenario(f, worker, client, runtime, approval, reader, report, calls)
            report["mcp_calls"] = calls
            for value in (approval, operator, reader, key.read_text(), *f.tokens.values()):
                check(value not in json.dumps(report), "Private value in evidence")
            validate(report)
        report["result"] = "PASS"
    finally:
        for server, task, sock in reversed(servers):
            server.should_exit = True
            await asyncio.wait_for(task, 5)
            sock.close()
        await f.asyncTearDown()
        # Never publish unvalidated model output, even when a check failed.
        if report["result"] == "PASS":
            dump(output / "result.json", report)
    print(report["result"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(main(args.image, args.output))

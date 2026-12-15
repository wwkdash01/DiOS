"""Principal-authorized runtime tools and opt-in controls."""

import asyncio

from dios_sdk import TaskClient, WorkloadError

from . import approvals, controls, images, traces
from .common import ID, Denied, select, tool

PAGE = dict(
    limit=dict(type="integer", minimum=1, maximum=100),
    cursor=dict(
        type="string", minLength=1, maxLength=4096, pattern="^[A-Za-z0-9_-]+={0,2}$"
    ),
)
RUN = dict(run_id=ID)
TOOLS = [
    tool(
        "dios_list_resources",
        "List authorized profiles and input IDs. No global model, skill or tool catalog.",
        {},
    ),
    tool(
        "dios_list_deployments",
        "List active deployment bindings from authorized profiles.",
        {},
    ),
    tool("dios_list_runs", "Page through visible runtime executions.", {}, PAGE),
    tool("dios_get_run", "Read an authorized execution summary.", RUN),
    tool(
        "dios_list_receipts",
        "Read tool receipt metadata for a run. Restricted pages contain no rows.",
        RUN,
        PAGE,
    ),
    tool(
        "dios_get_evidence",
        "Read one authorized evidence section, preserving access and pagination.",
        dict(
            **RUN,
            section=dict(
                type="string",
                enum=["attempts", "artifacts", "sources", "usage", "tools"],
            ),
        ),
        PAGE,
    ),
] + controls.TOOLS + approvals.TOOLS + [images.TOOL]
TOOLS.append(traces.TOOL)

IDENTITY = {"issuer", "audience", "scope", "id", "subject", "actor", "revision"}
SUMMARY = "id state version attempt_id created_at updated_at cancel_requested sample_id task_kind profile_id revision_ref deployment_id observed_at"
DEPLOYMENT = "id profile_digest deployment_id deployment_state revision_ref"
FIELDS = {
    "tools": "id attempt_id tool_id registration_digest arguments_digest state version approval_state created_at updated_at receipt_recorded result_recorded result_evidence",
    "attempts": "id epoch state started_at finished_at",
    "artifacts": "id attempt_id created_at",
    "sources": "id relation created_at verification",
    "usage": "attempt_id sequence kind quality recorded_at",
}


def verify(client, expected):
    identity = client.identity()
    if (
        identity.get("mode") != "principal"
        or set(expected) != IDENTITY
        or expected["audience"] != "dios-runtime"
        or any(identity["principal"].get(k) != v for k, v in expected.items())
    ):
        raise Denied("IDENTITY_CHANGED")
    return identity["profiles"]


def evidence_item(section, item):
    value = select(item, FIELDS[section] + " evidence_level")
    if section == "sources":
        for key in ("source", "target"):
            value[key] = select(item[key], "kind id version")
    if section in ("artifacts", "sources") and item.get("descriptor"):
        value["descriptor"] = select(item["descriptor"], "digest size")
    if section == "usage":
        value["values"] = {
            key: v
            for key, v in item["values"].items()
            if type(v) in (int, float)
            and key
            in (
                "inputTokens",
                "outputTokens",
                "totalTokens",
                "thoughtTokens",
                "cachedReadTokens",
                "cachedWriteTokens",
                "used",
                "size",
            )
        }
    return value


def query(client, name, args, profiles):
    if name in ("dios_list_resources", "dios_list_deployments"):
        items = []
        for row in client.profiles():
            if "run.submit" not in profiles.get(row["id"], []):
                continue
            view = select(row, DEPLOYMENT)
            if name == "dios_list_resources":
                view.update(
                    select(
                        row,
                        "name execution_kind governance policy_configured dynamic_inputs",
                    )
                )
                view["input_ids"] = [s for s in row["input_ids"] if isinstance(s, str)]
            elif not row.get("deployment_id"):
                continue
            items.append(view)
        return {"items": items}
    if name == "dios_list_runs":
        page = client.list(**args)
        return dict(
            select(page, "next_cursor observed_at"),
            items=[select(x, SUMMARY) for x in page["items"]],
        )
    run_id = args.pop("run_id")
    if name in ("dios_get_run", "dios_cancel_task"):
        run = (
            client.get(run_id)
            if name == "dios_get_run"
            else client.cancel(run_id, expected_version=args["expected_version"])
        )
        if run["id"] != run_id or "run.read" not in run["access"]:
            raise Denied("RUN_NOT_VISIBLE")
        return select(run, SUMMARY)
    section = args.pop("section", "tools")
    page = client.evidence(run_id, section=section, **args)
    root = page["root"]
    if (
        root["id"] != run_id
        or page["section"] != section
        or page["schema_version"] != 1
    ):
        raise Denied("EVIDENCE_MISMATCH")
    public = select(root, "id state version")
    public["execution"] = select(
        root["execution"],
        "profile_id profile_digest revision_ref deployment_id status digest sequence",
    )
    result = dict(
        select(page, "schema_version section observed_at"),
        root=public,
        items=[],
        next_cursor=None,
        access="restricted",
    )
    if page["access"] == "granted":
        result.update(
            access="granted",
            next_cursor=page["next_cursor"],
            items=[evidence_item(section, row) for row in page["items"]],
        )
    return result


async def execute(binding, name, args, check):
    url, row, token = binding
    if not controls.enabled(row, name):
        raise Denied("CONTROL_NOT_GRANTED")
    client = TaskClient(url, token, timeout=10, max_bytes=2 * 1024 * 1024)
    try:
        profiles = await asyncio.to_thread(verify, client, row["principal"])
        check()
        if name == traces.NAME:
            value = await traces.execute(binding, client, args, check)
        elif name == images.NAME:
            value = await images.execute(binding, client, args, profiles, check)
        elif name in approvals.NAMES:
            value = await approvals.execute(binding, client, name, args, check)
        elif name in controls.NAMES and name != "dios_cancel_task":
            value = await controls.agent_request(binding, name, args)
        else:
            value = await asyncio.to_thread(query, client, name, args, profiles)
        check()
        if await asyncio.to_thread(verify, client, row["principal"]) != profiles:
            raise Denied("PERMISSIONS_CHANGED")
        return value
    except WorkloadError as exc:
        raise Denied(exc.code, getattr(exc, "status", None)) from None

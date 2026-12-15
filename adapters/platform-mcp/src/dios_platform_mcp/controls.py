"""Optional, explicit per-binding controls for the existing Runtime origin."""

import re

import httpx

from . import approvals, images, traces
from .common import ID, Denied, select, tool

VERSION = {"type": "string", "pattern": "^[0-9a-f]{64}$"}
TARGET = {"agent_id": ID}
TOOLS = [
    tool("dios_list_agent_targets", "List explicitly delegated target Agent IDs.", {}),
    tool(
        "dios_get_agent_target",
        "Read approved configuration, version and observed service health.",
        TARGET,
    ),
    tool(
        "dios_configure_agent",
        "Apply only the displayed approved profile to an inactive target. Does not start it.",
        dict(**TARGET, expected_version=VERSION, profile_digest=VERSION),
        read=False,
    ),
    tool(
        "dios_cancel_task",
        "Request cancellation of a background Task at its observed version. Only state cancelled confirms cancellation.",
        dict(run_id=ID, expected_version={"type": "integer", "minimum": 0}),
        read=False,
    ),
]
NAMES = {t.name for t in TOOLS}


def enabled(row, name):
    if name in approvals.NAMES and not isinstance(row.get("approval"), dict):
        return False
    if (
        name not in {images.NAME, traces.NAME}
        and name not in NAMES
        and name not in approvals.NAMES
    ):
        return True
    allowed = row.get("controls", [])
    return isinstance(allowed, list) and name in allowed


async def agent_request(binding, name, args):
    url, _, token = binding
    path = url.rstrip("/") + "/api/os/runtime/agent-targets"
    if "agent_id" in args:
        path += "/" + args.pop("agent_id")
    async with httpx.AsyncClient(
        trust_env=False,
        follow_redirects=False,
        timeout=10,
        headers={"Authorization": "Bearer " + token},
    ) as client:
        if name == "dios_configure_agent":
            response = await client.post(path, json=args)
        else:
            response = await client.get(path)
    if not response.is_success:
        code = response.json().get("detail", "")
        if not isinstance(code, str) or not re.fullmatch("[A-Z][A-Z0-9_]{1,90}", code):
            code = "REQUEST_DENIED"
        raise Denied(code, response.status_code)
    data = response.json()
    if name == "dios_list_agent_targets":
        return {
            "items": [select(row, "agent_id can_configure") for row in data["items"]]
        }
    view = select(
        data,
        "agent_id version model profile_digest configured can_configure runtime_state healthy applied_version_verified",
    )
    for key in ("tools", "skills"):
        view[key] = [x for x in data[key] if isinstance(x, str)]
    return view

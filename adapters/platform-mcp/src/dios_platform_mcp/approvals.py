"""Relay an independently confirmed decision through the existing Runtime API."""

import asyncio
import hashlib
import json
import re
import secrets
import time
from pathlib import Path
from urllib.parse import quote

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .common import ID, Denied, select, tool
from .human_decision import encode, record_path, target

CALL = dict(run_id=ID, invocation_id=ID)
TOOLS = [
    tool(
        "dios_get_tool_decision",
        "Read authorized tool and approval metadata for one invocation.",
        CALL,
    ),
    tool(
        "dios_apply_tool_decision",
        "Submit only the authenticated independent decision already issued for this version. No dispatch.",
        dict(**CALL, expected_version=dict(type="integer", minimum=1)),
        read=False,
    ),
]
NAMES = {x.name for x in TOOLS}


def view(item, args):
    if item["id"] != args["invocation_id"] or item["run_id"] != args["run_id"]:
        raise Denied("INVOCATION_MISMATCH")
    return select(
        item,
        "id run_id attempt_id tool_id arguments_digest state version approval_state expired expires_at receipt_available",
    )


def private(path):
    path = Path(path)
    if (
        not path.is_absolute()
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_mode & 0o077
    ):
        raise ValueError
    with path.open("rb") as stream:
        data = stream.read(16385)
    if not 0 < len(data) <= 16384:
        raise ValueError
    return data


def proof(binding, item):
    url, row, token = binding
    try:
        config = row["approval"]
        path = record_path(config["directory"], item)
        record = json.loads(private(path))
        value = record["value"]
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(config["public_key"]))
        key.verify(bytes.fromhex(record["signature"]), encode(value))
        issued, expires = value["issued_at"], value["expires_at"]
        expected = dict(
            audience="dios-tool-approval-v1",
            origin=url,
            principal=row["principal"],
            target=target(item),
            decision=value["decision"],
            issued_at=issued,
            expires_at=expires,
        )
        if encode(value) != encode(expected) or value["decision"] not in (
            "approved",
            "denied",
        ):
            raise ValueError
        raw = private(config["approver_token_file"])
        credential = raw.decode("ascii").strip()
        if (
            not credential
            or not credential.isprintable()
            or any(c.isspace() for c in credential)
            or secrets.compare_digest(credential, token)
            or secrets.compare_digest(
                hashlib.sha256(credential.encode()).hexdigest(), row["token_sha256"]
            )
            or not secrets.compare_digest(
                hashlib.sha256(raw).hexdigest(), config["approver_token_sha256"]
            )
        ):
            raise ValueError
        if (
            type(issued) is not int
            or type(expires) is not int
            or not issued <= time.time() < expires
            or expires - issued > 120
            or expires > item["expires_at"]
        ):
            raise Denied("DECISION_EXPIRED")
        return credential, value
    except (ValueError, KeyError, TypeError, OSError, InvalidSignature):
        raise Denied("INDEPENDENT_DECISION_REQUIRED") from None


async def execute(binding, client, name, args, check):
    item = await asyncio.to_thread(client.tool, args["run_id"], args["invocation_id"])
    summary = view(item, args)
    if name == "dios_get_tool_decision":
        return summary
    if (
        type(args["expected_version"]) is not int
        or item["version"] != args["expected_version"]
    ):
        raise Denied("VERSION_CONFLICT")
    if (
        item["expired"]
        or item["state"] != "awaiting_approval"
        or item["approval_state"] != "pending"
    ):
        raise Denied("DECISION_NOT_PENDING")
    url, row, token = binding
    suffix = (
        "/runs/"
        + quote(args["run_id"], safe="")
        + "/tools/"
        + quote(args["invocation_id"], safe="")
        + "/approval"
    )
    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=10
    ) as http:
        check()
        credential, value = proof(binding, item)
        digest = hashlib.sha256(encode(value)).hexdigest()
        # One POST only. If the response is lost, read the authoritative version.
        response = await http.post(
            url.rstrip("/") + "/api/os/runtime" + suffix,
            headers={
                "Authorization": "Bearer " + token,
                "X-DiOS-Approver-Token": credential,
            },
            json=dict(
                expected_version=item["version"],
                decision=value["decision"],
                reason="decision:" + digest,
            ),
        )
    if not response.is_success:
        code = response.json().get("detail")
        if not isinstance(code, str) or not re.fullmatch("[A-Z][A-Z0-9_]{1,90}", code):
            code = "DECISION_UNCONFIRMED"
        raise Denied(code, response.status_code)
    result = response.json()
    if (
        result.get("approver") != row["principal"]["subject"]
        or result.get("approval_state") != value["decision"]
        or result.get("version") != item["version"] + 1
    ):
        raise Denied("DECISION_UNCONFIRMED")
    return view(result, args)

"""Trusted application helper. Never install a signing key in the MCP process."""

import hashlib
import json
import os
import tempfile
import time
from pathlib import Path


def encode(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


def target(item):
    return {
        k: item[k]
        for k in (
            "run_id",
            "id",
            "attempt_id",
            "tool_id",
            "arguments_digest",
            "version",
        )
    }


def record_path(directory, item):
    root = Path(directory)
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid decision directory")
    return root / (hashlib.sha256(encode(target(item))).hexdigest() + ".json")


def publish_decision(*, directory, signer, origin, principal, reviewed, decision):
    """Call only after authenticating the person and confirming this exact review."""
    now = int(time.time())
    if (
        decision not in ("approved", "denied")
        or reviewed["state"] != "awaiting_approval"
        or reviewed["approval_state"] != "pending"
        or reviewed["expires_at"] <= now + 1
    ):
        raise ValueError("Decision unavailable")
    value = dict(
        audience="dios-tool-approval-v1",
        origin=origin,
        principal=principal,
        target=target(reviewed),
        decision=decision,
        issued_at=now,
        expires_at=min(now + 120, int(reviewed["expires_at"])),
    )
    path = record_path(directory, reviewed)
    data = encode(dict(value=value, signature=signer.sign(encode(value)).hex()))
    with tempfile.NamedTemporaryFile(dir=directory) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
        # Never replace a decision for the same invocation version.
        os.link(f.name, path)
    return path

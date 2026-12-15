"""Join public admission facts to the caller's visible active deployment pointers."""

import asyncio
import json
import math
import re

import httpx
from dios_sdk import WorkloadError

from .common import Denied, tool

NAME = "dios_list_approved_images"
IDENTIFIER = r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,159}"
TOOL = tool(
    NAME,
    "Page through current approved images. Compare visible deployment pointers only. Admission never activates an image.",
    {},
    {
        "after": {"type": "string", "pattern": "^" + IDENTIFIER + "$"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 50},
    },
)


def record(item, grants):
    fields = dict(
        id=IDENTIFIER,
        profile_id=IDENTIFIER,
        revision_ref=IDENTIFIER,
        image=r"sha256:[0-9a-f]{64}",
        profile_digest=r"[0-9a-f]{64}",
        platform=r"[A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_.-]{1,64}",
    )
    if (
        not isinstance(item, dict)
        or any(
            not isinstance(item.get(k), str) or not re.fullmatch(pattern, item[k])
            for k, pattern in fields.items()
        )
        or item.get("state") != "passed"
        or item.get("activation") != "separate_approval_required"
        or type(item.get("version")) is not int
        or item["version"] < 1
        or type(item.get("finished_at")) not in (int, float)
        or not math.isfinite(item["finished_at"])
    ):
        raise Denied("ADMISSION_MISMATCH")
    if "run.read" not in grants.get(item["profile_id"], []):
        raise Denied("ADMISSION_NOT_VISIBLE")
    return {
        k: item[k] for k in (*fields, "version", "finished_at", "state", "activation")
    }


async def page(binding, args, grants):
    url, _, token = binding
    limit = args.get("limit", 30)
    if type(limit) is not int or (
        "after" in args and not re.fullmatch(IDENTIFIER, args["after"])
    ):
        raise Denied("INVALID_ARGUMENTS")
    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=10
    ) as http:
        async with http.stream(
            "GET",
            url.rstrip("/") + "/api/os/runtime/approved-images",
            headers={"Authorization": "Bearer " + token},
            params=args,
        ) as response:
            if not response.is_success:
                raise Denied("ADMISSIONS_UNAVAILABLE", response.status_code)
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > 512 * 1024:
                    raise Denied("ADMISSION_MISMATCH")
    value = json.loads(raw)
    rows = value["items"]
    if not isinstance(rows, list) or len(rows) > limit:
        raise Denied("ADMISSION_MISMATCH")
    items = [record(x, grants) for x in rows]
    after = args.get("after", "")
    for item in items:
        if item["id"] <= after:
            raise Denied("ADMISSION_MISMATCH")
        after = item["id"]
    cursor = value["next_after"]
    if cursor is not None and (len(items) != limit or cursor != after):
        raise Denied("ADMISSION_MISMATCH")
    return {"items": items, "next_after": cursor}


def observation(item, grants, profiles):
    if "run.submit" not in grants[item["profile_id"]]:
        return {"reason": "DEPLOYMENT_NOT_VISIBLE"}
    if profiles is None:
        return {"reason": "PROFILE_LOOKUP_UNAVAILABLE"}
    matches = [p for p in profiles if p.get("id") == item["profile_id"]]
    if len(matches) != 1 or not matches[0].get("deployment_id"):
        return {"reason": "NO_VISIBLE_DEPLOYMENT_BINDING"}
    profile = matches[0]
    state = profile.get("deployment_state")
    if state not in ("ready", "draining", "pending", "failed"):
        return {"reason": "DEPLOYMENT_STATE_UNCONFIRMED"}
    if not profile.get("revision_ref") or not profile.get("profile_digest"):
        return {"reason": "DEPLOYMENT_BINDING_UNCONFIRMED", "state": state}
    if profile["revision_ref"] != item["revision_ref"]:
        reason = "DIFFERENT_ACTIVE_REVISION"
    elif profile["profile_digest"] != item["profile_digest"]:
        reason = "PROFILE_DIGEST_MISMATCH"
    else:
        reason = "ACTIVE_BINDING_MATCHES"
    return {"reason": reason, "state": state}


async def execute(binding, client, args, grants, check):
    approved = await page(binding, args, grants)
    profiles = None
    if any("run.submit" in grants[x["profile_id"]] for x in approved["items"]):
        check()
        try:
            profiles = await asyncio.to_thread(client.profiles)
        except WorkloadError:
            pass
        check()
        if await page(binding, args, grants) != approved:
            raise Denied("ADMISSIONS_CHANGED")
    for item in approved["items"]:
        item["deployment_observation"] = observation(item, grants, profiles)
    return approved

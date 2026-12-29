"""Local enrollment during an isolated deployment maintenance window."""
import json
import os
from pathlib import Path
import secrets

from sqlalchemy import select

from app.config import settings
from app.models.tables import Agent
from app.services.service_app_binding import deployment_target, require_service
from .database import RuntimeErrorCode
from .principal_admin_schema import receipts, require
from .principal_updates import locked_catalog, publish, stage, serialized
from .principals import FilePrincipals
from .store import digest, identifier
from .work_policy import FileWorkPolicy


def check(condition):
    if not condition:
        raise RuntimeErrorCode("REGISTRATION_CONFLICT")


def private(path):
    p = Path(path)
    info = p.stat()
    check(p.resolve(strict=True) == p and p.is_file() and info.st_nlink == 1
          and info.st_uid == p.parent.stat().st_uid == os.getuid()
          and not (info.st_mode | p.parent.stat().st_mode) & 0o077)
    for shared in (settings.workspace_root, settings.host_workspace_root, settings.shared_cli_root,
                   settings.host_shared_cli_root, settings.runtime_artifacts_root, settings.runtime_profiles_dir):
        check(not shared or not p.is_relative_to(Path(shared).resolve()))
    return p


async def unused(store, provider, request, current, pid):
    history = request["history"]
    check(type(request["generation"]) is int and request["generation"] == len(history) + 1)
    for generation, record in enumerate(history, 1):
        check(type(record["generation"]) is int and record["generation"] == generation)
        old = provider.parse(serialized(record["catalog"]))
        check(old["issuer"] == current["issuer"] and pid not in old["principals"])
    check(not (history[0]["catalog"] if history else current)["principals"])
    async with store.db.read(store.scope) as c:
        await require(c)
        used = select(receipts.c.actor).where(
            (receipts.c.actor == pid) | (receipts.c.request["principal_id"].as_string() == pid))
        check((await c.execute(used.limit(1))).first() is None)


async def register(store, sessions, file):
    request = json.loads(private(file).read_bytes())
    check(set(request) == {"principal", "service", "purpose", "scope", "issuer", "policy", "key",
                           "isolated", "generation", "catalog", "history"} and isinstance(request["history"], list))
    pid, purpose, service = (request[k] for k in ("principal", "purpose", "service"))
    for value in (pid, service, request["key"]):
        identifier(value)
        check(value.strip())
    check(request["isolated"] is True and request["scope"] == settings.runtime_scope == store.scope)
    check(purpose in ("operator", "application"))
    key = digest(request["key"])
    fingerprint = digest(request)

    async def target():
        policy = private(settings.runtime_policy_file)
        config = FileWorkPolicy(settings.runtime_policy_file).configuration()
        permission = deployment_target(config, service)
        check(digest(config) == request["policy"])
        catalog = private(config["identity_catalog"])
        async with sessions() as db:
            await require_service(db, permission["resource_id"])
            roots = await db.scalars(select(Agent.workspace_path).where(Agent.workspace_path != ""))
            for workspace in roots:
                check(not any(p.is_relative_to(Path(workspace).resolve()) for p in (private(file), catalog, policy)))
        return catalog, permission

    catalog, permission = await target()
    with locked_catalog(catalog) as path:
        check(await target() == (path, permission))
        provider = FilePrincipals(path)
        current = provider.document()
        check(current["issuer"] == request["issuer"])
        rows = current["principals"]
        result = dict(principal_id=pid, revision=1, enabled=False)
        for name, row in rows.items():
            if row.get("registration_key") == key:
                check(name == pid and row["registration_request"] == fingerprint and row["revision"] == 1
                      and row["purpose"] == purpose and row["scope"] == store.scope and not row["enabled"])
                return result
        check(pid not in rows and digest(current) == request["catalog"])
        await unused(store, provider, request, current, pid)
        grant = {service: dict(actions=[], permissions=[permission])} if purpose == "application" else {}
        seed = dict(sha256=secrets.token_hex(32), enabled=False, not_before=0, expires_at=1)
        rows[pid] = dict(subject=pid, actor=pid, scope=store.scope, revision=1, purpose=purpose,
                         enabled=False, expires_at=1, tokens=[seed], profiles=grant, retired=[],
                         registration_key=key, registration_request=fingerprint)
        revoked = {k: dict(v, enabled=False, revision=v["revision"] + 1,
                           tokens=[dict(t, enabled=False) for t in v["tokens"]]) for k, v in rows.items()}
        provider.parse(serialized(dict(current, principals=revoked)))
        staged = stage(path, current)
        try:
            check(await target() == (path, permission))
            check(digest(provider.document()) == request["catalog"] and json.loads(private(file).read_bytes()) == request)
            publish(staged, path)
            check(provider.document() == current)
            return result
        finally:
            staged.unlink(missing_ok=True)

"""Local operator grants. Catalog and durable history must agree before use."""
import hashlib
import json
import os
import secrets
import time

from sqlalchemy import select

from app.config import settings
from app.services.service_app_binding import deployment_target
from .database import RuntimeErrorCode
from .principal_admin_schema import receipts, require
from .principal_registration import private
from .principal_updates import locked_catalog, publish, serialized, stage
from .store import digest, identifier
from .work_policy import FileWorkPolicy


def allow(ok):
    if not ok:
        raise RuntimeErrorCode("AUTH_ACTION_DENIED")


async def history(c, scope, doc, pid, row):
    await require(c)
    records = (await c.execute(select(receipts).where(
        receipts.c.scope == scope, receipts.c.actor == pid))).mappings().all()
    allow(row["scope"] == scope and row["subject"] == row["actor"] == pid)
    versions = {r["response"]["revision"]: r for r in records}
    allow(sorted(versions) == list(range(2, len(records) + 2)) and row["revision"] == len(records) + 1)
    if records:
        allow(versions[row["revision"]]["request"]["state"] == digest([doc["issuer"], row]))
    return {r["key"]: r for r in records}


async def authenticated(store, doc, pid, proof):
    row = doc["principals"].get(pid, {})
    allow(row.get("purpose") == "operator" and row["enabled"] and row["revision"] > 1)
    async with store.db.read(store.scope) as c:
        await history(c, store.scope, doc, pid, row)
    token, = row["tokens"]
    allow(token["enabled"] and token["not_before"] <= time.time() < min(token["expires_at"], row["expires_at"])
          and proof and proof != settings.access_token
          and secrets.compare_digest(token["sha256"], hashlib.sha256(proof.encode()).hexdigest()))
    return row


def check_grant(provider, config, doc, row):
    reserved = {k: dict(v, enabled=False, revision=v["revision"] + 1,
                        tokens=[dict(t, enabled=False) for t in v["tokens"]]) for k, v in doc["principals"].items()}
    provider.parse(serialized(dict(doc, principals=reserved)))
    allow(row["profiles"])
    for service, grant in row["profiles"].items():
        target = deployment_target(config, service)
        for p in grant["permissions"]:
            app = doc["principals"].get(p["resource_id"], {})
            allow(app.get("purpose") == "application" and app["scope"] == row["scope"]
                  and app["profiles"] == {service: dict(actions=[], permissions=[target])}
                  and p == dict(target, action=p["action"], resource_kind="application", resource_id=p["resource_id"]))


async def maintain(store, file):
    request = private(file)
    body = json.loads(request.read_bytes())
    grant = body.get("action") == "grant"
    fields = {"action", "key", "scope", "principal", "revision", "issuer", "catalog", "isolated"}
    allow(set(body) == (fields | {"profiles", "expires_at"} if grant else fields))
    allow(body["isolated"] is True and (grant or body["action"] == "revoke") and type(body["revision"]) is int)
    identifier(body["key"])
    allow(body["key"].strip())
    key, pid = digest(body["key"]), body["principal"]
    policy = FileWorkPolicy(private(settings.runtime_policy_file))
    config = policy.configuration()
    with locked_catalog(private(config["identity_catalog"])) as path:
        provider = policy.identity_provider()
        allow(provider is not None and provider.path == path)
        doc = provider.document()
        row = doc["principals"].get(pid, {})
        allow(row.get("purpose") == "operator" and body["issuer"] == doc["issuer"]
              and body["scope"] == settings.runtime_scope == store.scope and path.parent == request.parent)
        async with store.db.read(store.scope) as c:
            existing = (await history(c, store.scope, doc, pid, row)).get(key)
        if existing:
            allow(existing["request_digest"] == digest(body) and existing["response"]["revision"] == row["revision"])
            return existing["response"]
        allow(body["catalog"] == digest(doc) and row["revision"] == body["revision"] and row["enabled"] != grant)
        row.update(revision=row["revision"] + 1, enabled=grant, profiles=body.get("profiles", {}))
        token, = row["tokens"]
        token["enabled"] = grant
        if grant:
            now, expires = time.time(), body["expires_at"]
            allow(type(expires) is int and expires > now)
            secret = secrets.token_urlsafe(32)
            row["retired"].append(token["sha256"])
            row["expires_at"] = expires
            token.update(sha256=hashlib.sha256(secret.encode()).hexdigest(), not_before=now, expires_at=expires)
            check_grant(provider, config, doc, row)
            output = path.parent / (key + ".credential")
            allow(not output.exists())
        result = dict(principal_id=pid, revision=row["revision"], enabled=grant)
        staged = stage(path, doc)
        try:
            async with store.db.transaction(store.scope) as c:
                allow(digest(provider.document()) == body["catalog"] and policy.configuration() == config)
                await c.execute(receipts.insert().values(scope=store.scope, actor=pid, key=key,
                    request_digest=digest(body), request=dict(principal_id=pid, state=digest([doc["issuer"], row])),
                    response=result, created_at=await store.db.now(c)))
            publish(staged, path)
            if grant:
                with os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as target:
                    target.write(secret)
            return result
        finally:
            staged.unlink(missing_ok=True)


def permit(operator, app, pid, action):
    allow(app.get("purpose") == "application" and app["scope"] == operator["scope"]
          and app["actor"] == app["subject"] == pid and len(app["profiles"]) == 1)
    service, = app["profiles"]
    target, = app["profiles"][service]["permissions"]
    expected = dict(target, action=action, resource_kind="application", resource_id=pid)
    allow(expected in operator["profiles"].get(service, {}).get("permissions", []))
    return service, target

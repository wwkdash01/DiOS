"""Dedicated application changes under the registration catalog writer lock."""

import hashlib
import secrets
import time

from .principal_admin_schema import receipts, require
from .principal_operator import allow, authenticated, permit
from .principal_receipt_upgrade import transitions, unissued
from .principal_updates import publish, stage, serialized
from .store import digest, identifier


class Control:
    def __init__(self, console, provider, pid, body):
        identifier(pid)
        self.store, self.provider, self.pid, self.body = console.store, provider, pid, body
        self.console = console
        self.doc = provider.document()
        self.row = self.doc["principals"].get(pid, {})
        allow(self.doc["issuer"] == body.issuer and self.store.scope == body.scope)
        self.query = receipts.select().where(receipts.c.scope == body.scope, receipts.c.actor == pid)

    async def load(self, proof, action):
        self.operator = await authenticated(self.store, self.doc, self.body.person, proof)
        self.service, self.target = permit(self.operator, self.row, self.pid, action)
        self.key = digest([self.body.person, self.body.key])
        self.signature = digest([action, self.pid, self.body.model_dump(exclude_none=True), self.operator])
        async with self.store.db.read(self.body.scope) as c:
            await require(c)
            self.records = {r["key"]: r for r in (await c.execute(self.query)).mappings()}
        self.closed = transitions(self.records, self.row["registration_key"])
        self.current = len(self.closed) + 1
        self.existing = self.records.get(self.key)
        if self.existing:
            allow(self.existing["request_digest"] == self.signature)

    def stamp(self):
        return digest([self.body.issuer, self.row])

    def consistent(self):
        return self.current == self.row["revision"] and (self.current == 1 or self.closed[self.current] == self.stamp())

    async def save(self, state, *, publish_row=False, extra=None):
        staged = stage(self.provider.path, self.doc) if publish_row else None
        result = dict(principal_id=self.pid, revision=self.row["revision"], state=state)
        data = dict(principal_id=self.pid, registration=self.row["registration_key"], stamp=self.stamp())
        if extra:
            data.update(extra)
        try:
            if self.existing and state != "revoked":
                async with self.store.db.transaction(self.body.scope) as c:
                    changed = await c.execute(receipts.update().where(
                        receipts.c.scope == self.body.scope, receipts.c.actor == self.pid,
                        receipts.c.key == self.key, receipts.c.request_digest == self.signature
                    ).values(request=data, response=result))
                    allow(changed.rowcount == 1)
            elif not self.existing:
                async with self.store.db.transaction(self.body.scope) as c:
                    await c.execute(receipts.insert().values(scope=self.body.scope, actor=self.pid,
                        key=self.key, request_digest=self.signature, request=data, response=result,
                        created_at=await self.store.db.now(c)))
            if staged:
                publish(staged, self.provider.path)
            return result
        finally:
            if staged:
                staged.unlink(missing_ok=True)

    async def revoke(self):
        if self.existing and self.consistent():
            return self.existing["response"]
        revision = self.row["revision"]
        allow(self.body.revision <= revision and (self.consistent() or self.existing))
        # A revoke racing a replacement seals the newest generation of this same target.
        self.row.update(revision=revision + 1, enabled=False)
        self.row["tokens"][0]["enabled"] = False
        if self.existing:
            allow(self.current == revision + 1 and self.closed[self.current] == self.stamp()
                  and self.existing["response"]["revision"] == self.current)
        return await self.save("revoked", publish_row=True)

    async def ready(self):
        from app.db.database import async_session
        from app.services.service_app_binding import deployment_target, require_service
        verify = getattr(self.console, "verify_service_ready", None)
        allow(verify is not None and await verify(self.service, dict(self.target)) is True)
        async with async_session() as db:
            await require_service(db, self.target["resource_id"])
        config = self.console.policy.configuration()
        allow(self.provider.document() == self.doc and str(self.provider.path) == config["identity_catalog"]
              and deployment_target(config, self.service) == self.target
              and min(self.operator["expires_at"], getattr(self, "deadline", float("inf"))) > time.time())

    def check_original(self):
        if self.body.operation is None:
            allow(self.current == 1)
            return
        allow(self.current > 1)
        slot, = self.row["tokens"]
        if self.body.operation == "replace":
            allow(self.row["enabled"] and slot["enabled"]
                  and slot["not_before"] <= time.time() < min(slot["expires_at"], self.row["expires_at"]))
        else:
            # Expiration alone cannot prove that a clock rollback won't revive a credential.
            allow(not self.row["enabled"] and not slot["enabled"])

    async def issue(self, step, proof):
        allow(self.body.context and self.consistent())
        permit(self.operator, self.row, self.pid, "receive")
        if step == "status":
            allow(self.existing)
            return self.existing["response"]
        await self.ready()
        allow(self.current == self.body.revision)
        self.check_original()
        if step == "issue":
            if self.existing:
                return self.existing["response"]
            if self.body.operation is None:
                allow(unissued(self.row, self.records))
            allow(not any(r["response"]["revision"] == self.current and
                          r["response"]["state"] in ("pending", "delivered") for r in self.records.values()))
            return await self.save("pending", extra={"deadline": time.time() + 300})
        allow(self.existing)
        data = self.existing["request"]
        allow("deadline" in data and data["stamp"] == self.stamp() and data["deadline"] - 300 <= time.time() < data["deadline"])
        if step == "receive":
            allow(self.existing["response"]["state"] == "pending")
            self.deadline = data["deadline"]
            secret = secrets.token_urlsafe(32)
            token = dict(sha256=hashlib.sha256(secret.encode()).hexdigest(), enabled=True,
                         not_before=time.time(), expires_at=time.time() + 86400)
            result = await self.save("delivered", extra=dict(deadline=data["deadline"], candidate=token))
            return dict(result, value=secret)
        allow(step == "activate" and self.existing["response"]["state"] == "delivered")
        token = data["candidate"]
        allow(proof and token["not_before"] <= time.time() < token["expires_at"]
              and secrets.compare_digest(hashlib.sha256(proof.encode()).hexdigest(), token["sha256"]))
        if self.current > 1:
            self.row["retired"].append(self.row["tokens"][0]["sha256"])
        self.row.update(enabled=True, tokens=[token], revision=self.current + 1, expires_at=token["expires_at"])
        reserved = dict(self.row, enabled=False, tokens=[dict(token, enabled=False)], revision=self.current + 2)
        self.provider.parse(serialized(dict(self.doc, principals={**self.doc["principals"], self.pid: reserved})))
        return await self.save("active", publish_row=True)


async def verify_active(provider, doc, pid, row):
    from app.config import settings
    from .database import Database
    from .principal_updates import locked_catalog
    with locked_catalog(provider.path):
        allow(doc == provider.document())
        db = Database(settings.runtime_database_url)
        try:
            async with db.read(row["scope"]) as c:
                await require(c)
                query = receipts.select().where(receipts.c.scope == row["scope"], receipts.c.actor == pid)
                records = {r["key"]: r for r in (await c.execute(query)).mappings()}
                closed = transitions(records, row["registration_key"])
                allow(len(closed) + 1 == row["revision"] and closed[row["revision"]] == digest([doc["issuer"], row]))
        finally:
            await db.close()

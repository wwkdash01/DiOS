"""Dedicated application changes under the registration catalog writer lock."""

from .principal_admin_schema import receipts, require
from .principal_operator import allow, authenticated, permit
from .principal_receipt_upgrade import transitions
from .principal_updates import publish, stage
from .store import digest, identifier


class Control:
    def __init__(self, console, provider, pid, body):
        identifier(pid)
        self.store, self.provider, self.pid, self.body = console.store, provider, pid, body
        self.doc = provider.document()
        self.row = self.doc["principals"].get(pid, {})
        allow(self.doc["issuer"] == body.issuer and self.store.scope == body.scope)
        self.query = receipts.select().where(receipts.c.scope == body.scope, receipts.c.actor == pid)

    async def load(self, proof, action):
        self.operator = await authenticated(self.store, self.doc, self.body.person, proof)
        self.service, self.target = permit(self.operator, self.row, self.pid, action)
        self.key = digest([self.body.person, self.body.key])
        self.signature = digest([action, self.pid, self.body.model_dump(), self.operator])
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

    async def save(self, state, *, publish_row=False):
        staged = stage(self.provider.path, self.doc) if publish_row else None
        result = dict(principal_id=self.pid, revision=self.row["revision"], state=state)
        data = dict(principal_id=self.pid, registration=self.row["registration_key"], stamp=self.stamp())
        try:
            if not self.existing:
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

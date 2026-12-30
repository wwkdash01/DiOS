"""Service profiles can be frozen but cannot enter the Task queue."""

import asyncio
import hashlib
import json
import os
import secrets
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy import event, select, text

from app.config import settings
from app.models.tables import Agent, ManagedServiceOwner
from app.runtime.authorization import authorize_work
from app.runtime.database import RuntimeErrorCode
from app.runtime.execution_revisions import compile_profile, load_profile, publish_profile
from app.runtime.package_lock import manifest
from app.runtime.principal_updates import update
from app.runtime.revisions import Revisions
from app.runtime.schema import attempts, runs
from app.runtime.store import digest
from app.runtime.work_auth_schema import work
from app.runtime.work_authorizations import WorkAuthorizationVerifier
from app.services import managed_admission
from app.services.managed_service_recovery import CallOwner, reconcile
from tests import test_managed_runtime as fixtures
from tests.package_admission_fixtures import admit_fixture
from tests.test_adapter_admission import frozen, harness
from tests.test_runtime_capacity import CapacityScenarios
from tests.work_auth_fixtures import policy_fixture


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        runtime = CapacityScenarios()
        runtime.postgres = bool(os.getenv("DIOS_TEST_POSTGRES_URL"))
        await runtime.asyncSetUp()
        self.addAsyncCleanup(runtime.asyncTearDown)
        self.db, self.root, self.store = runtime.db, runtime.root, runtime.store
        item = manifest(harness(transport="service-http-v1", max_input_bytes=256))
        await admit_fixture(self.db, runtime.scope, self.root, item)
        self.raw = dict(frozen(item), bridge="service-http-v1")
        self.raw.pop("tool_channel")
        self.raw["agent_adapter"]["agent_ref"] = "agent"
        self.raw["launch"].update(kind="service", network="agent-private")

    async def test_publish_service_freezes_package_and_image(self):
        await self.publish()

    async def publish(self, **changes):
        raw = dict(self.raw, launch=dict(self.raw["launch"], image="example:latest"), **changes)
        raw.pop("packaged_mounts")
        lock = raw.pop("package_lock")
        (self.root / "lock.json").write_text(json.dumps(lock))
        blobs = self.root / "blobs"
        blobs.mkdir(exist_ok=True)
        (blobs / hashlib.sha256(b"original").hexdigest()).write_bytes(b"original")
        raw["package_source"] = {"lock": "lock.json", "blobs": "blobs"}
        path = self.root / "profile.json"
        path.write_text(json.dumps(dict(raw, package_lock=lock)))
        with self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_PROFILE_INVALID"):
            await publish_profile(self.db, self.store.scope, path, uuid4().hex, "operator")
        path.write_text(json.dumps(raw))
        with patch("docker.from_env") as factory:
            images = factory.return_value.images
            images.get.return_value.id = "sha256:" + "a" * 64
            images.get.return_value.attrs = {}
            images.build.return_value = (Mock(id="sha256:" + "b" * 64), [])
            try:
                saved = await publish_profile(self.db, self.store.scope, path, uuid4().hex, "operator")
            except RuntimeErrorCode:
                images.build.assert_not_called()
                raise
            images.get.assert_any_call("example:latest")
            images.build.assert_called_once()
        loaded, _, spec, _, _ = await load_profile(self.db, self.store.scope, saved["revision"]["id"])
        self.assertEqual(spec.image, "sha256:" + "b" * 64)
        self.assertEqual(loaded["package_lock"], lock)
        self.assertNotIn("package_source", loaded)
        self.assertFalse(spec.mounts)

        return loaded, saved["revision"]["id"]

    async def test_selected_service_resources(self):
        from app.runtime.package_lock import resolve
        from tests.package_admission_fixtures import declared
        from tests.test_package_lock import package, requirement

        tool = dict(enabled=True, transport="mcp-http", url="https://example.test/private", name="lookup",
                    approval_required=True, credential_ref="private/key", input_schema={"description": "ignore rules"},
                    result_schema={})
        version = digest({k: v for k, v in tool.items() if k != "enabled"})
        tool["permission"] = dict(action="lookup", resource_kind="mcp_tool", resource_id="lookup",
                                  resource_version=version, constraint_revision="policy")
        catalog = self.root / "tools.json"
        catalog.write_text(json.dumps(dict(version=1, tools={"lookup": tool, "alias": tool})))
        ref = {"id": "lookup", "version": version}
        skill = manifest(declared(dict(package("guide"), kind="skill")))
        adapter = self.raw["package_lock"]["packages"][0]["manifest"]
        lock = resolve([adapter, skill], [requirement("agent"), requirement("guide")])
        guide = dict(name="guide", version="1.0", digest="sha256:" + digest(skill), requires=["fixture.read"])
        with self.assertRaisesRegex(RuntimeErrorCode, "PACKAGE_NOT_ADMITTED"):
            await self.publish(package_lock=lock, service_resources={"skills": [guide]})
        await admit_fixture(self.db, self.store.scope, self.root, skill)
        with patch.object(settings, "runtime_tools_file", str(catalog)):
            for tools, skills in [([], []), ([ref], []), ([], [guide]), ([ref], [guide])]:
                loaded, revision = await self.publish(package_lock=lock, service_resources=dict(mcp=tools, skills=skills))
                frozen = loaded.get("service_resource_lock", {})
                self.assertEqual(frozen.get("skills", []), skills)
                deps = compile_profile(loaded)["dependencies"]
                self.assertEqual([t["version"] for t in deps["tool"]], [t["version"] for t in tools])
                self.assertEqual(len(deps["skill"]), 1)
                self.assertEqual([t["id"] for t in frozen.get("mcp", [])], [t["id"] for t in tools])
                self.assertNotIn("service_resources", loaded)
                self.assertNotRegex(json.dumps(loaded), "private/key|example.test/private|ignore rules")
            for bad in [[ref, ref], [ref, dict(ref, id="alias")],
                        [dict(ref, version="f" * 64)], [dict(ref, headers={})]]:
                with self.assertRaises(RuntimeErrorCode):
                    await self.publish(service_resources={"mcp": bad})
            catalog.write_text(json.dumps(dict(version=1, tools={"lookup": dict(tool, enabled=False)})))
            with self.assertRaisesRegex(RuntimeErrorCode, "TOOL_NOT_AVAILABLE"):
                await self.publish(service_resources={"mcp": [ref]})
            self.assertEqual((await load_profile(self.db, self.store.scope, revision))[0], loaded)
        frozen["mcp"][0]["url"] = tool["url"]
        with self.assertRaises(RuntimeErrorCode):
            compile_profile(loaded)

    async def test_service_resource_source_is_not_a_lock(self):
        from app.runtime.worker import read_profile
        with self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_PROFILE_INVALID"):
            compile_profile(dict(self.raw, service_resources={}))
        with self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_PROFILE_INVALID"):
            read_profile("", value=dict(id="task", bridge="jsonl-v1", service_resources={}))

    async def configure(self):
        revisions = Revisions(self.db, self.store.scope)
        saved = await revisions.create(uuid4().hex, compile_profile(self.raw), actor="operator")
        self.ref = saved["revision"]["id"]
        _, name, spec, _, refs = await load_profile(self.db, self.store.scope, self.ref)
        self.claim = {"profile_id": name, "profile_digest": spec.fingerprint(), "revision_ref": self.ref}
        self.policy, _ = policy_fixture(self.root, name, spec)
        config = self.policy.configuration()
        config["profiles"][name]["work_scope"] = "project"
        self.policy.path.write_text(json.dumps(config))
        return name, spec, refs

    async def test_service_cannot_enter_task_queue_even_with_work_scope(self):
        name, spec, refs = await self.configure()
        grant = self.policy.admission(name, spec.fingerprint(), refs)
        self.assertEqual(grant["work_scope"], "project")
        value = {"runtime_profile": name, "profile_digest": spec.fingerprint()}
        binding = {"protocol": self.raw["bridge"], "call_id": "call", "request_digest": "a" * 64}
        for attempt in (value, dict(value, transport_binding=binding)):
            with self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_CALL_BINDING_REQUIRED"):
                await self.store.submit("service:call", attempt, revision_ref=self.ref, authorization=grant)
        async with self.db.read(self.store.scope) as c:
            pending = runs.select().select_from(runs.outerjoin(attempts))
            self.assertIsNone((await c.execute(pending.where(runs.c.scope == self.store.scope))).first())

    async def test_service_disallows_credentials_and_task_only_options(self):
        for option in ({"environment": {"API_KEY": "private"}}, {"mounts": []}, {"network": "host"},
                       {"command": ["run\x00"]}, {"command": ["run", "a\x00b"]},
                       {"network": "bridge"}, {"network": "none"}, {"network": "container:other"}):
            with self.subTest(option=option), self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_PROFILE_INVALID"):
                compile_profile({**self.raw, "launch": {**self.raw["launch"], **option}})
        with self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_PROFILE_INVALID"):
            compile_profile(dict(self.raw, governance={"mode": "e2ag", "token": "private"}))
        with self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_PROFILE_INVALID"):
            compile_profile(dict(self.raw, secrets=[{"ref": "model/key", "version": "v1", "target": "/run/secrets/key"}]))
        with self.assertRaisesRegex(RuntimeErrorCode, "PACKAGE_EXECUTION_BINDING_INVALID"):
            compile_profile(dict(self.raw, packaged_mounts=self.raw["packaged_mounts"] + [{"target": "/other"}]))


class RegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixtures.ManagedRuntimeTests.asyncSetUp(self)
        self.addAsyncCleanup(fixtures.ManagedRuntimeTests.asyncTearDown, self)
        await ServiceTests.asyncSetUp(self)
        self.worker = await CapacityScenarios.worker(self)
        self.enterContext(patch.object(settings, "runtime_scope", self.store.scope))
        await ServiceTests.configure(self)
        self.owner = CallOwner(registration=self.store)
        async with self.sessions() as db:
            (await db.get(Agent, "agent")).mode = "service"
            await self.owner.begin(db, "agent")
        self.addAsyncCleanup(self.owner.close)
        self.request = {"messages": [{"role": "user", "content": "private"}]}

    def submit(self, request=None, *, principal=None):
        return self.owner.submit(self.store, self.ref, self.policy, self.request if request is None else request, principal=principal)

    async def test_unstarted_owner_cannot_submit_for_an_active_call(self):
        other = CallOwner()
        other.id = self.owner.id
        with self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_CALL_NOT_ACTIVE"):
            await other.submit(self.store, self.ref, self.policy, self.request)
        self.assertIsNone(await self.store.claim(*self.worker, **self.claim))

    async def test_concurrent_retries_store_one_digest_and_no_attempt(self):
        results = await asyncio.gather(*(self.submit() for _ in range(4)))
        async with self.db.read(self.store.scope) as c:
            row = (await c.execute(select(runs).where(runs.c.scope == self.store.scope))).mappings().one()
        self.assertEqual({result["id"] for result in results}, {row["id"]})
        self.assertEqual(row["idempotency_key"], "service:" + self.owner.id)
        self.assertEqual(row["input"]["transport_binding"]["request_digest"], digest(self.request))
        self.assertIsNone(row["attempt_id"])
        self.assertEqual((await self.store.get(row["id"]))["attempts"], [])
        attempt = await self.store.claim(*self.worker, **self.claim)
        self.assertEqual(attempt["run_id"], row["id"])
        await self.owner.close()
        self.assertTrue((await self.store.get(row["id"]))["cancel_requested"])
        with self.assertRaisesRegex(RuntimeErrorCode, "AUTH_REVOKED"), patch.object(managed_admission, "dispatch") as send:
            await authorize_work(self.store, results[0], attempt, "execute",
                                 verifier=WorkAuthorizationVerifier(self.store, self.policy))
            await send(self.owner.id)
        send.assert_not_awaited()
        self.adapter.start.assert_not_awaited()

    async def test_closed_queued_run_cannot_be_claimed_after_commit_cancellation(self):
        caller = asyncio.current_task()

        @event.listens_for(self.db.engine.sync_engine, "after_cursor_execute")
        def cancel_insert(conn, cursor, statement, *args):
            if "INSERT INTO runtime_runs" in statement:
                event.listen(conn, "commit", lambda _: caller.cancel(), once=True)

        with self.assertRaises(asyncio.CancelledError):
            await self.submit()
        await self.owner.close()
        self.assertIsNone(await self.store.claim(*self.worker, **self.claim))
        closed = await self.store.get(self.owner.receipt[0])
        self.assertEqual((closed["state"], closed["attempts"]), ("cancelled", []))

    async def test_original_only_reconciles_after_projection_failure(self):
        run = await self.submit()
        with patch("sqlalchemy.ext.asyncio.AsyncSession.commit", side_effect=OSError), self.assertRaises(OSError):
            await self.owner.close()
        self.assertEqual((await self.store.get(run["id"]))["state"], "cancelled")
        self.assertEqual(await reconcile(self.owner.id), "unknown")
        self.assertEqual(await reconcile(self.owner.id, original=self.owner), "failed")
        self.assertEqual(await reconcile(self.owner.id, original=self.owner), "failed")

    async def test_lost_owner_withdraws_only_matching_original(self):
        run = await self.submit()
        change = runs.update().where(runs.c.id == run["id"])
        wrong = dict(run["input"]["transport_binding"], call_id="other")
        async with self.db.transaction(self.store.scope) as c:
            await c.execute(change.values(input=dict(run["input"], transport_binding=wrong)))
        with self.assertRaisesRegex(RuntimeErrorCode, "IDEMPOTENCY_CONFLICT"):
            await self.submit()
        with patch.object(settings, "runtime_scope", "unrelated"):
            self.assertEqual(await self.owner.close(), "unknown")
        self.assertEqual(await reconcile(self.owner.id, original=self.owner), "unknown")
        async with self.db.transaction(self.store.scope) as c:
            await c.execute(change.values(input=run["input"], input_digest="0" * 64))
        self.assertEqual(await reconcile(self.owner.id, original=self.owner), "unknown")
        self.assertEqual((await self.store.get(run["id"]))["state"], "queued")
        async with self.db.transaction(self.store.scope) as c:
            await c.execute(change.values(input_digest=run["input_digest"]))
        self.assertEqual(await reconcile(self.owner.id, original=self.owner), "failed")
        self.assertEqual((await self.store.get(run["id"]))["state"], "cancelled")

    async def test_existing_receipt_waits_for_current_authority(self):
        person = self.principals()["alice"]
        await self.submit(principal=person)
        await self.queue_registration(person, enabled=False)
        with self.assertRaisesRegex(RuntimeErrorCode, "AUTH_PRINCIPAL_REVOKED"):
            await self.pending

    async def test_missing_call_owner_cannot_queue_a_run(self):
        async with self.sessions() as db:
            await db.delete(await db.get(ManagedServiceOwner, self.owner.id))
            await db.commit()
        with self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_CALL_OWNERSHIP_UNVERIFIED"):
            await self.submit()
        self.assertIsNone(await self.store.claim(*self.worker, **self.claim))

    async def test_call_binds_one_run_without_persisting_chat_or_dispatching(self):
        first = await self.submit()
        self.assertEqual(first["id"], (await self.submit())["id"])
        self.assertEqual(first["input"]["transport_binding"]["call_id"], self.owner.id)
        self.assertNotIn("private", json.dumps(first["input"]))
        for request, code in [(dict(self.request, stream=True), "IDEMPOTENCY_CONFLICT"),
                              ({"text": "中" * 100}, "ADAPTER_INPUT_TOO_LARGE")]:
            with self.subTest(code=code), self.assertRaisesRegex(RuntimeErrorCode, code):
                await self.submit(request)
        self.assertIsNone(await self.store.claim(*self.worker))
        await managed_admission.dispatch(self.owner.id)
        with self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_CALL_ALREADY_DISPATCHED"):
            await self.submit()
        self.adapter.start.assert_not_awaited()

    def principals(self):
        config = self.policy.configuration()
        name = self.raw["id"]
        permissions = config["profiles"][name]["permissions"]["caller"]
        catalog = self.root / "principals.json"
        config["identity_catalog"] = str(catalog)
        self.policy.path.write_text(json.dumps(config))
        now = time.time()
        tokens = {key: secrets.token_urlsafe(32) for key in ("alice", "bob", "outside")}
        rows = {
            key: dict(subject=key, actor="service", scope=scope, enabled=True, revision=1,
                      expires_at=now + 3600, profiles={name: dict(actions=["run.submit"], permissions=permissions)},
                      tokens=[dict(sha256=hashlib.sha256(tokens[key].encode()).hexdigest(),
                                   enabled=True, not_before=now, expires_at=now + 3600)])
            for key, scope in (("alice", self.store.scope), ("bob", self.store.scope), ("outside", "other"))
        }
        doc = dict(version=1, issuer="fixture", audience="dios-runtime", principals=rows)
        catalog.write_text(json.dumps(doc))
        provider = self.policy.identity_provider()
        return {key: provider.authenticate(token, rows[key]["scope"]) for key, token in tokens.items()}

    async def test_call_requires_a_current_principal_in_the_same_scope(self):
        people = self.principals()
        with self.assertRaisesRegex(RuntimeErrorCode, "AUTH_UNAUTHENTICATED"):
            await self.submit(principal=people["outside"])
        run = await self.submit(principal=people["alice"])
        self.assertEqual(run["id"], (await self.submit(principal=people["alice"]))["id"])
        with self.assertRaisesRegex(RuntimeErrorCode, "IDEMPOTENCY_CONFLICT"):
            await self.submit(principal=people["bob"])
        receipt = await update(self.store, self.policy.identity_provider().path, "alice", 1, {"enabled": False})
        self.assertEqual(receipt["direct_work_revoked"], 1)
        with self.assertRaisesRegex(RuntimeErrorCode, "AUTH_PRINCIPAL_REVOKED"):
            await self.submit(principal=people["alice"])
        attempt = await self.store.claim(*self.worker, **self.claim)
        with self.assertRaisesRegex(RuntimeErrorCode, "AUTH_PRINCIPAL_REVOKED"):
            await authorize_work(self.store, run, attempt, "execute",
                                 verifier=WorkAuthorizationVerifier(self.store, self.policy))

    async def queue_registration(self, principal, **changes):
        # PostgreSQL revision reads take the same advisory lock. Read the immutable
        # snapshot before the competing write so only the submission is queued.
        if self.db.write_gate is None:
            snapshot = await load_profile(self.db, self.store.scope, self.ref)
            self.enterContext(patch("app.runtime.execution_revisions.load_profile", return_value=snapshot))

        async def enqueue():
            self.pending = asyncio.create_task(self.submit(principal=principal))
            async with asyncio.timeout(5):
                if self.db.write_gate:
                    while not self.db.write_gate.snapshot()["queued"]:
                        await asyncio.sleep(0.005)
                else:
                    # Match only this scope's 64-bit transaction lock (Database._transaction).
                    key = hashlib.sha256(self.store.scope.encode()).digest()
                    waiting = text(
                        "SELECT 1 FROM pg_locks WHERE locktype='advisory' AND NOT granted "
                        "AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) "
                        "AND classid=:hi AND objid=:lo AND objsubid=1"
                    )
                    parts = {"hi": int.from_bytes(key[:4], "big"), "lo": int.from_bytes(key[4:8], "big")}
                    async with self.db.engine.connect() as c:
                        while not await c.scalar(waiting, parts):
                            await asyncio.sleep(0.005)
        if changes:
            return await update(self.store, self.policy.identity_provider().path, "alice", 1, changes, authorize=enqueue)
        return enqueue

    async def assert_registration_rejected(self, code):
        with self.assertRaisesRegex(RuntimeErrorCode, code):
            await self.pending
        async with self.db.read(self.store.scope) as c:
            for table in (runs, work):
                self.assertIsNone(await c.scalar(select(table.c.id).where(table.c.scope == self.store.scope)))
            self.assertIsNone(await c.scalar(select(attempts.c.id).where(attempts.c.worker_id == self.worker[0])))
        self.assertIsNone(await self.store.claim(*self.worker, **self.claim))

    async def test_disable_committed_before_queued_registration(self):
        receipt = await self.queue_registration(self.principals()["alice"], enabled=False)
        self.assertEqual(receipt["direct_work_revoked"], 0)
        await self.assert_registration_rejected("AUTH_PRINCIPAL_REVOKED")

    async def test_revision_changed_while_registration_queued(self):
        await self.queue_registration(self.principals()["alice"], expires_at=time.time() + 1800)
        await self.assert_registration_rejected("AUTH_PRINCIPAL_REVOKED")

    async def test_policy_changed_while_registration_queued(self):
        enqueue = await self.queue_registration(self.principals()["alice"])
        async with self.db.transaction(self.store.scope):
            await enqueue()
            config = self.policy.configuration()
            config["profiles"][self.raw["id"]]["work_scope"] = "other"
            self.policy.path.write_text(json.dumps(config))
        await self.assert_registration_rejected("WORK_POLICY_CHANGED")

    async def test_closed_call_and_changed_policy_or_version(self):
        await self.submit()
        config = self.policy.configuration()
        for key, target in (("subject", config), ("work_scope", config["profiles"][self.raw["id"]])):
            with self.subTest(key=key), patch.dict(target, {key: "other"}):
                self.policy.path.write_text(json.dumps(config))
                with self.assertRaisesRegex(RuntimeErrorCode, "IDEMPOTENCY_CONFLICT"):
                    await self.submit()
        self.raw["launch"]["image"] = "sha256:" + "a" * 64
        await ServiceTests.configure(self)
        with self.assertRaisesRegex(RuntimeErrorCode, "IDEMPOTENCY_CONFLICT"):
            await self.submit()
        await self.owner.close()
        with self.assertRaisesRegex(RuntimeErrorCode, "SERVICE_CALL_NOT_ACTIVE"):
            await self.submit()

"""Maintenance-window registration against a real catalog, card and runtime DB."""
import json
import unittest
from unittest.mock import patch

from app.config import settings
from app.models.tables import Agent
from app.runtime.database import RuntimeErrorCode
from app.runtime.principal_updates import locked_catalog, publish, update
from app.runtime.principals import FilePrincipals
from app.runtime.store import digest
from sqlalchemy.ext.asyncio import async_sessionmaker
import test_service_app_binding as fixtures


class RegistrationTests(unittest.IsolatedAsyncioTestCase):
    save = fixtures.ServiceBindingTests.save
    asyncTearDown = fixtures.ServiceBindingTests.asyncTearDown

    async def asyncSetUp(self):
        await fixtures.ServiceBindingTests.asyncSetUp(self)
        self.original = self.directory["principals"]
        self.directory["principals"] = {}
        self.save()
        self.policy.path.chmod(0o600)
        self.request = self.root / "registration.json"
        self.params = dict(scope="one", issuer=self.directory["issuer"], service="front",
                           principal="new", purpose="application", key="one", isolated=True,
                           policy=digest(self.config), generation=1, history=[], catalog=digest(self.directory))

    async def register(self, **changes):
        from app.runtime.principal_registration import register
        self.request.write_text(json.dumps(dict(self.params, **changes)))
        self.request.chmod(0o600)
        return await register(self.console.store, async_sessionmaker(self.agents.bind), self.request)

    async def test_first_registration_and_replay(self):
        with self.assertRaisesRegex(RuntimeErrorCode, "AUTH_ACTION_DENIED"):
            await update(self.console.store, self.identities, "new", 1, {"enabled": True})
        result = await self.register()
        self.assertEqual(result, dict(principal_id="new", revision=1, enabled=False))
        before = self.identities.read_bytes()
        self.assertEqual(self.identities.stat().st_mode & 0o777, 0o600)
        self.assertEqual(await self.register(), result)
        provider = FilePrincipals(self.identities)
        row = provider.document()["principals"]["new"]
        self.assertEqual(row["profiles"], self.grants)
        self.assertFalse(row["tokens"][0]["enabled"])
        with self.assertRaises(RuntimeErrorCode):
            provider.current(provider.binding(self.directory, "new", row))
        for changes in (dict(principal="different"), dict(key="other"), dict(purpose="operator")):
            with self.assertRaises(RuntimeErrorCode):
                await self.register(**changes)
        self.assertEqual(self.identities.read_bytes(), before)
        history = [dict(generation=1, catalog=self.directory)]
        await self.register(key="next", principal="owner", purpose="operator", history=history,
                            generation=2, catalog=digest(provider.document()))
        self.assertEqual(provider.document()["principals"]["owner"]["profiles"], {})

    async def test_lock_drift_and_invalid_window(self):
        with locked_catalog(self.identities), self.assertRaisesRegex(RuntimeErrorCode, "IDENTITY_UPDATE_BUSY"):
            await self.register()
        before = self.identities.read_bytes()
        for changes in (dict(issuer="wrong"), dict(scope="wrong"), dict(isolated=False),
                        dict(policy="pending"), dict(generation=2), dict(catalog="stale"),
                        dict(state="pending"), dict(history={}), dict(principal=" ")):
            with self.assertRaises(RuntimeErrorCode):
                await self.register(**changes)
        with patch.object(settings, "workspace_root", self.root), self.assertRaises(RuntimeErrorCode):
            await self.register()
        alias = self.root / "alias"
        alias.hardlink_to(self.identities)
        with self.assertRaises(RuntimeErrorCode):
            await self.register()
        alias.unlink()
        second = await self.agents.get(Agent, "second")
        second.workspace_path = str(self.root)
        await self.agents.commit()
        with self.assertRaises(RuntimeErrorCode):
            await self.register()
        second.workspace_path = ""
        await self.agents.delete(await self.agents.get(Agent, "first"))
        await self.agents.commit()
        with self.assertRaises(RuntimeErrorCode):
            await self.register()
        self.assertEqual(self.identities.read_bytes(), before)

    async def test_ambiguous_history_and_capacity(self):
        history = [dict(generation=1, catalog=self.directory.copy())]
        self.directory["principals"] = self.original
        self.save()
        self.params.update(catalog=digest(self.directory))
        with self.assertRaises(RuntimeErrorCode):
            await self.register()
        with self.assertRaises(RuntimeErrorCode):
            await self.register(generation=2, history=[dict(history[0], generation=True)])
        history.append(dict(generation=2, catalog=self.directory.copy()))
        self.directory["principals"] = {}
        self.save()
        with self.assertRaises(RuntimeErrorCode):
            await self.register(principal="a", generation=3, history=history, catalog=digest(self.directory))
        self.directory["principals"] = {str(i): dict(self.row, tokens=[dict(self.row["tokens"][0],
            sha256=digest(i))]) for i in range(256)}
        self.save()
        before = self.identities.read_bytes()
        with self.assertRaises(RuntimeErrorCode):
            await self.register(generation=2, history=history[:1], catalog=digest(self.directory))
        self.assertEqual(before, self.identities.read_bytes())

    async def test_unknown_token_does_not_resolve_service(self):
        from app.services.service_app_binding import authorize_application
        with self.assertRaisesRegex(RuntimeErrorCode, "AUTH_UNAUTHENTICATED"):
            await authorize_application(self.agents, self.tokens["a"], "unknown")

    async def test_rename_interruption(self):
        before = self.identities.read_bytes()
        def interrupted(*args):
            publish(*args)
            raise OSError()
        for fault in (OSError(), interrupted):
            with patch("app.runtime.principal_registration.publish", side_effect=fault), self.assertRaises(OSError):
                await self.register()
            if isinstance(fault, OSError):
                self.assertEqual(before, self.identities.read_bytes())
        self.assertFalse((await self.register())["enabled"])
        self.assertEqual(len(json.loads(self.identities.read_bytes())["principals"]), 1)
        self.assertFalse(list(self.root.glob(".identity-update-*")))


class OperatorTests(unittest.IsolatedAsyncioTestCase):
    register = RegistrationTests.register
    save = RegistrationTests.save
    asyncTearDown = RegistrationTests.asyncTearDown

    async def asyncSetUp(self):
        await RegistrationTests.asyncSetUp(self)
        self.provider = FilePrincipals(self.identities)
        await self.register()
        await self.register_person("owner")
        self.grant = self.operation()

    async def register_person(self, pid):
        await self.register(key=pid, principal=pid, purpose="operator",
                            history=[dict(generation=1, catalog=self.directory)],
                            generation=2, catalog=digest(self.provider.document()))

    def operation(self, action="grant", pid="owner", key="control", **changes):
        import time
        document = self.provider.document()
        body = dict(scope="one", issuer=document["issuer"], principal=pid,
                    revision=document["principals"][pid]["revision"], key=key,
                    isolated=True, action=action, catalog=digest(document))
        if action == "grant":
            permissions = [dict(self.permission, resource_kind="application", resource_id="new", action=a)
                           for a in ("issue", "receive", "replace", "regrant", "revoke")]
            body.update(expires_at=int(time.time()) + 600, profiles={"front": dict(actions=[], permissions=permissions)})
        return dict(body, **changes)

    async def apply(self, body):
        from app.runtime.principal_operator import maintain
        self.request.write_text(json.dumps(body))
        return await maintain(self.console.store, self.request)

    def secret(self, key="control"):
        return self.root / (digest(key) + ".credential")

    async def test_issue_replay_revoke_regrant(self):
        from app.runtime.principal_operator import authenticated
        result = await self.apply(self.grant)
        secret = self.secret().read_text()
        self.assertEqual(self.secret().stat().st_mode & 0o777, 0o600)
        self.assertEqual(result["revision"], 2)
        self.assertNotIn(secret, json.dumps(result))
        self.assertNotIn(secret, self.identities.read_text())
        self.secret().unlink()
        self.assertEqual(await self.apply(self.grant), result)
        self.assertFalse(self.secret().exists())
        with self.assertRaises(RuntimeErrorCode):
            self.provider.authenticate(secret, "one")
        with self.assertRaises(RuntimeErrorCode):
            await self.apply(dict(self.grant, expires_at=self.grant["expires_at"] + 20))
        await authenticated(self.console.store, self.provider.document(), "owner", secret)
        original = self.identities.read_bytes()
        revoked = self.operation("revoke", key="stop")
        self.assertFalse((await self.apply(revoked))["enabled"])
        self.assertFalse((await self.apply(revoked))["enabled"])
        grant = self.operation(key="new-grant")
        self.assertEqual((await self.apply(grant))["revision"], 4)
        new = self.secret("new-grant").read_text()
        self.assertNotEqual(new, secret)
        await authenticated(self.console.store, self.provider.document(), "owner", new)
        with self.assertRaises(RuntimeErrorCode):
            await authenticated(self.console.store, self.provider.document(), "owner", secret)
        self.identities.write_bytes(original)
        with self.assertRaises(RuntimeErrorCode):
            await authenticated(self.console.store, self.provider.document(), "owner", secret)

    async def test_refuse_mixed_or_wrong_grants(self):
        import copy
        before = self.identities.read_bytes()
        for changes in (dict(action="run.read"), dict(resource_id="absent"), dict(resource_kind="agent_service"),
                        dict(resource_version="wrong"), dict(constraint_revision="stale")):
            request = copy.deepcopy(self.grant)
            request["profiles"]["front"]["permissions"][0].update(changes)
            with self.assertRaises(RuntimeErrorCode):
                await self.apply(request)
        for changes in (dict(profiles={}), dict(profiles=self.task_profiles), dict(scope="other"),
                        dict(principal="new"), dict(issuer="old"), dict(isolated=False),
                        dict(revision=True), dict(expires_at=0), dict(tokens=[])):
            with self.assertRaises(RuntimeErrorCode):
                await self.apply(dict(self.grant, **changes))
        self.assertEqual(before, self.identities.read_bytes())
        with locked_catalog(self.identities), self.assertRaisesRegex(RuntimeErrorCode, "IDENTITY_UPDATE_BUSY"):
            await self.apply(self.grant)

    async def test_full_catalog_can_revoke_without_new_slot(self):
        await self.apply(self.grant)
        self.directory = self.provider.document()
        for i in range(254):
            self.directory["principals"][str(i)] = dict(self.row, tokens=[dict(self.row["tokens"][0], sha256=digest(i))])
        self.save()
        self.assertEqual(len(self.provider.document()["principals"]), 256)
        self.identities.write_bytes(self.identities.read_bytes().ljust(262144))
        self.assertFalse((await self.apply(self.operation("revoke", key="stop")))["enabled"])
        row = self.provider.document()["principals"]["owner"]
        self.assertFalse(row["profiles"])
        self.assertFalse(row["tokens"][0]["enabled"])

    async def test_publication_interrupted(self):
        from app.runtime.principal_operator import authenticated
        await self.apply(self.grant)
        original = self.secret().read_text()
        def interrupted(*args):
            publish(*args)
            raise OSError()
        with patch("app.runtime.principal_operator.publish", side_effect=interrupted), self.assertRaises(OSError):
            await self.apply(self.operation("revoke", key="stop"))
        with self.assertRaises(RuntimeErrorCode):
            await authenticated(self.console.store, self.provider.document(), "owner", original)
        self.assertFalse(list(self.root.glob(".identity-update-*")))

    async def test_competing_maintenance_processes(self):
        import asyncio
        import os
        import sys
        self.request.write_text(json.dumps(self.grant))
        self.request.chmod(0o600)
        async def process():
            env = dict(os.environ, DIOS_RUNTIME_SCOPE="one", DIOS_RUNTIME_POLICY_FILE=str(self.policy.path),
                       DIOS_RUNTIME_DATABASE_URL=str(self.db.engine.url))
            task = await asyncio.create_subprocess_exec(sys.executable, "-B", "-m", "app.runtime.cli",
                "identity-operator", "--file", str(self.request), env=env, stdout=asyncio.subprocess.PIPE)
            out, _ = await task.communicate()
            return json.loads(out)
        first, second = await asyncio.gather(process(), process())
        receipt = dict(principal_id="owner", revision=2, enabled=True)
        self.assertIn(receipt, (first, second))
        for result in (first, second):
            self.assertIn(result, (receipt, {"error": "IDENTITY_UPDATE_BUSY"}))
        self.assertEqual(await process(), receipt)
        self.assertEqual(self.provider.document()["principals"]["owner"]["revision"], 2)
        self.assertEqual(len(list(self.root.glob("*.credential"))), 1)

    async def test_failure_before_publish_freezes_old_credential(self):
        from app.runtime.principal_operator import authenticated
        await self.apply(self.grant)
        original = self.secret().read_text()
        with patch("app.runtime.principal_operator.publish", side_effect=OSError()), self.assertRaises(OSError):
            await self.apply(self.operation("revoke", key="stop"))
        with self.assertRaises(RuntimeErrorCode):
            await authenticated(self.console.store, self.provider.document(), "owner", original)

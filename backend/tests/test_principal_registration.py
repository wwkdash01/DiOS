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

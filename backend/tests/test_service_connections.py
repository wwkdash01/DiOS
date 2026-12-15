"""Service-side connection ownership and replay boundaries."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from cryptography.fernet import Fernet
from fastapi import HTTPException

from app.runtime.database import RuntimeErrorCode
from app.services.service_runs.identity import Claims
from app.services.service_tool_gateway import connections as connections
from app.services.service_tool_gateway.policy import Binding


class UserConnectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, value in [("key", Fernet.generate_key()), ("secret", b"test-client")]:
            (root / name).write_bytes(value)
            (root / name).chmod(0o600)
        env = patch.dict(
            os.environ,
            DIOS_CONNECTION_STORE=str(root / "store"),
            DIOS_CONNECTION_KEY_FILE=str(root / "key"),
        )
        env.start()
        self.addCleanup(env.stop)
        self.row = Binding(
            app_id="demo",
            agent_id="front",
            sub="a",
            iss="app",
            audience="non1-workforce",
            allow=[],
            oauth=dict(
                issuer="https://id.invalid/realms/test",
                client_id="gateway",
                resource="https://n.invalid/mcp",
                subject="mapped-a",
                scope="openid non1.read",
                secret_file=str(root / "secret"),
                callback="https://d.invalid/callback",
                return_url="https://demo.invalid/",
            ),
        )
        self.claims = Claims(
            app_id="demo",
            agent_id="front",
            sub="a",
            iss="app",
            aud="dios",
            thread_id="a",
            run_id="r",
            jti="one",
            iat=int(time.time()),
            exp=int(time.time()) + 60,
        )
        select = patch.object(connections, "select_row", return_value=self.row)
        self.select = select.start()
        self.addCleanup(select.stop)
        self.client = MagicMock()
        self.client.__enter__.return_value = self.client
        self.client.fetch_token.return_value = dict(
            token_type="Bearer",
            access_token="private-access",
            expires_in=300,
            expires_at=int(time.time()) + 300,
            refresh_token="private-refresh",
        )
        self.client.get.return_value.json.return_value = {"sub": "mapped-a"}

    def op(self, op):
        return connections.operation("unused", self.claims, self.row.audience, op)

    def start(self):
        url = self.op("start")["authorization_url"]
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query["resource"], [self.row.oauth.resource])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertNotIn("test-client", url)
        return query["state"][0]

    def finish(self, state):
        with patch.object(
            connections.ResourceClient, "client", return_value=self.client
        ):
            return connections.complete(
                "unused", state, "one-code", self.row.oauth.issuer
            )

    def test_bound_callback_encrypted_storage_and_disconnect(self):
        state = self.start()
        with self.assertRaises(HTTPException) as replay:
            self.op("start")
        self.assertEqual(replay.exception.status_code, 409)
        self.assertEqual(self.finish(state), self.row.oauth.return_url)
        with self.assertRaises(HTTPException):
            self.finish(state)
        self.assertEqual(
            connections.credential(self.row, self.row.oauth.resource), "private-access"
        )
        raw = (connections.directory() / "connections.sqlite").read_bytes()
        self.assertNotIn(b"private-access", raw)
        self.assertNotIn(b"private-refresh", raw)
        with self.assertRaises(RuntimeErrorCode):
            connections.credential(self.row, "https://other.invalid/mcp")
        with self.assertRaises(RuntimeErrorCode):
            connections.credential(
                self.row.model_copy(update={"sub": "b"}), self.row.oauth.resource
            )
        self.claims.jti = "two"
        with patch.object(
            connections.ResourceClient, "client", return_value=self.client
        ):
            self.assertFalse(self.op("disconnect")["connected"])
        self.client.revoke_token.assert_called_once()
        with self.assertRaises(RuntimeErrorCode):
            connections.credential(self.row, self.row.oauth.resource)

    def test_wrong_user_never_connects(self):
        state = self.start()
        self.client.get.return_value.json.return_value = {"sub": "other"}
        with self.assertRaises(HTTPException) as denied:
            self.finish(state)
        self.assertEqual(denied.exception.status_code, 403)
        with self.assertRaises(RuntimeErrorCode):
            connections.credential(self.row, self.row.oauth.resource)

    def test_policy_change_before_callback(self):
        state = self.start()
        self.select.return_value = self.row.model_copy(update={"allow": ["a" * 64]})
        with self.assertRaises(HTTPException):
            self.finish(state)
        self.client.fetch_token.assert_not_called()

    def test_disconnect_invalidates_pending_callback(self):
        state = self.start()
        self.claims.jti = "two"
        self.op("disconnect")
        with self.assertRaises(HTTPException):
            self.finish(state)

    def test_expired_state_and_wrong_issuer(self):
        state = self.start()
        with self.assertRaises(HTTPException):
            connections.complete("unused", state, "code", "https://untrusted.invalid")
        self.claims.jti = "two"
        state = self.start()
        with patch.object(connections.time, "time", return_value=time.time() + 200):
            with self.assertRaises(HTTPException):
                self.finish(state)

    def test_mixed_credentials_denied(self):
        with self.assertRaises(ValueError):
            Binding.model_validate(
                {
                    **self.row.model_dump(),
                    "token_file": "/tmp/token",
                    "token_sha256": "0" * 64,
                }
            )

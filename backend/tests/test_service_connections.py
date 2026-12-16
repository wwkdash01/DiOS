"""Service-side connection ownership and replay boundaries."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from app.runtime.database import RuntimeErrorCode
from app.services.service_runs.identity import Claims
from app.services.service_tool_gateway import connections
from app.services.service_tool_gateway.policy import Binding
from cryptography.fernet import Fernet
from fastapi import HTTPException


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
            oauth={
                "issuer": "https://id.invalid",
                "introspection_client_id": "verifier",
                "endpoints": {
                    k: "https://id.invalid/oauth/" + k
                    for k in ["authorization", "token", "revocation", "introspection"]
                },
                "client_id": "gateway",
                "resource": "https://n.invalid/mcp",
                "subject": "mapped-a",
                "scope": "non1.read",
                "secret_file": str(root / "secret"),
                "callback": "https://d.invalid/callback",
                "return_url": "https://demo.invalid/",
            },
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
        self.client.fetch_token.return_value = {
            "token_type": "Bearer",
            "access_token": "private-access",
            "expires_in": 300,
            "expires_at": int(time.time()) + 300,
            "refresh_token": "private-refresh",
        }
        self.claims_doc = {
            "active": True,
            "sub": "mapped-a",
            "iss": self.row.oauth.issuer,
            "client_id": "gateway",
            "aud": self.row.oauth.resource,
            "exp": int(time.time()) + 300,
            "scope": "non1.read",
        }
        request = patch.object(connections.httpx.Client, "post")
        self.post_patch = request
        self.inspect = request.start()
        self.addCleanup(request.stop)
        self.inspect.return_value.raise_for_status.return_value.json.return_value = (
            self.claims_doc
        )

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

    def callback_client(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.state.service_tools_path = "unused"
        app.include_router(connections.router)
        return self.enterContext(TestClient(app, follow_redirects=False))

    def test_declined_renewal_consumes_state_without_replacing_grant(self):
        self.finish(self.start())
        self.claims.jti = "renew"
        state = self.start()
        client = self.callback_client()
        path = "/v1/service-tools/callback"
        params = {
            "state": state,
            "error": "access_denied",
            "return_url": "https://untrusted.invalid/",
        }
        result = client.get(path, params=params)
        self.assertEqual(result.status_code, 303)
        self.assertEqual(result.headers["location"], self.row.oauth.return_url)
        self.assertEqual(result.headers["referrer-policy"], "no-referrer")
        self.assertEqual(client.get(path, params=params).status_code, 400)
        self.assertEqual(
            client.get(path, params={"state": state, "code": "retry"}).status_code, 400
        )
        self.assertEqual(
            connections.credential(self.row, self.row.oauth.resource), "private-access"
        )
        self.client.revoke_token.assert_not_called()

    def test_invalid_callbacks_cannot_redirect(self):
        client = self.callback_client()
        path = "/v1/service-tools/callback"
        for i, (query, status) in enumerate(
            [
                ("error=access_denied&iss=other", 403),
                ("error=access_denied&code=ambiguous", 400),
                ("error=server_error&error_description=private-text", 502),
                ("error=access_denied&error=other", 400),
                ("state=other&error=access_denied", 400),
                ("code=", 400),
            ]
        ):
            self.claims.jti = str(i)
            state = self.start()
            response = client.get(f"{path}?state={state}&{query}")
            self.assertEqual(response.status_code, status)
            self.assertNotIn("location", response.headers)
            self.assertNotIn("private-text", response.text)
        response = client.get(path + "?error=access_denied&state=unknown")
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("location", response.headers)

    def test_wrong_user_never_connects(self):
        state = self.start()
        self.claims_doc["sub"] = "other"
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
        with (
            patch.object(connections.time, "time", return_value=time.time() + 200),
            self.assertRaises(HTTPException),
        ):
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

    def test_public_client_never_sends_verifier_credentials(self):
        with self.row.oauth.client() as client:
            self.assertEqual(client.token_endpoint_auth_method, "none")
            self.assertIsNone(client.client_secret)

    def test_revocation_invalidates_status(self):
        self.finish(self.start())
        self.claims.jti = "two"
        self.claims_doc["active"] = False
        self.assertFalse(self.op("status")["connected"])
        with self.assertRaises(RuntimeErrorCode):
            connections.credential(self.row, self.row.oauth.resource)

    def test_cross_resource_and_bad_scope(self):
        for name, value in [
            ("aud", [self.row.oauth.resource, "other"]),
            ("scope", "other"),
            ("client_id", "other"),
            ("exp", 0),
        ]:
            with (
                self.subTest(name=name),
                patch.dict(self.claims_doc, {name: value}),
                self.assertRaises(HTTPException),
            ):
                self.row.oauth.verify(self.client.fetch_token.return_value)

    def test_rotation_is_not_bounded_by_first_access_expiry(self):
        self.finish(self.start())
        now = time.time() + 301
        self.claims_doc["exp"] = now + 300
        self.client.refresh_token.return_value = {
            "token_type": "Bearer",
            "access_token": "new",
            "refresh_token": "rotated",
            "expires_at": now + 300,
        }
        with (
            patch.object(connections.time, "time", return_value=now),
            patch.object(
                connections.ResourceClient, "client", return_value=self.client
            ),
        ):
            for _ in range(2):
                self.assertEqual(
                    connections.credential(self.row, self.row.oauth.resource), "new"
                )
        self.client.refresh_token.assert_called_once()

    def test_lost_refresh_not_replayed(self):
        self.finish(self.start())
        self.client.refresh_token.side_effect = TimeoutError
        with (
            patch.object(connections.time, "time", return_value=time.time() + 301),
            patch.object(
                connections.ResourceClient, "client", return_value=self.client
            ),
        ):
            for _ in range(2):
                with self.assertRaises(RuntimeErrorCode):
                    connections.credential(self.row, self.row.oauth.resource)
        self.client.refresh_token.assert_called_once()

    def test_status_rotates_once_with_parallel_readers(self):
        from concurrent.futures import ThreadPoolExecutor

        self.finish(self.start())
        now = time.time() + 301
        self.claims.jti = "rotate"
        self.claims_doc["exp"] = now + 300
        self.client.refresh_token.return_value = {
            "token_type": "Bearer",
            "access_token": "new",
            "refresh_token": "rotated",
            "expires_at": now + 300,
        }
        with (
            patch.object(connections.time, "time", return_value=now),
            patch.object(
                connections.ResourceClient, "client", return_value=self.client
            ),
            ThreadPoolExecutor(4) as executor,
        ):
            status = executor.submit(self.op, "status")
            readers = [
                executor.submit(
                    connections.credential, self.row, self.row.oauth.resource
                )
                for _ in range(4)
            ]
            self.assertEqual(status.result(), {"connected": True})
            self.assertEqual([r.result() for r in readers], ["new"] * 4)
        self.client.refresh_token.assert_called_once_with(
            self.row.oauth.endpoint("token"),
            refresh_token="private-refresh",
            scope=None,
            resource=self.row.oauth.resource,
        )
        self.assertLessEqual(self.inspect.call_count, 3)
        with connections.store() as db:
            self.assertEqual(
                connections.read(db, connections.key(self.row))["refresh_token"],
                "rotated",
            )

    def test_authlib_refresh_omits_unsorted_scopes_on_wire(self):
        import httpx

        cfg = self.row.oauth.model_copy(update={"scope": "non1.write non1.read"})
        self.row = self.row.model_copy(update={"oauth": cfg})
        self.select.return_value = self.row
        self.claims_doc["scope"] = "non1.read non1.write"
        self.finish(self.start())
        self.post_patch.stop()
        now = time.time() + 301
        self.claims_doc["exp"] = now + 300
        bodies = []

        def handle(request):
            body = parse_qs(request.content.decode(), keep_blank_values=True)
            if str(request.url) == cfg.endpoint("introspection"):
                self.assertEqual(body, {"token": ["new"]})
                return httpx.Response(200, json=self.claims_doc)
            self.assertEqual(str(request.url), cfg.endpoint("token"))
            self.assertNotIn("authorization", request.headers)
            bodies.append(body)
            return httpx.Response(
                200,
                json={
                    "token_type": "Bearer",
                    "access_token": "new",
                    "refresh_token": "rotated",
                    "expires_in": 300,
                    "scope": self.claims_doc["scope"],
                },
            )

        with (
            patch.object(connections.time, "time", return_value=now),
            patch.object(httpx.HTTPTransport, "handle_request", side_effect=handle),
        ):
            self.assertEqual(connections.credential(self.row, cfg.resource), "new")
        self.assertEqual(
            bodies,
            [
                {
                    "grant_type": ["refresh_token"],
                    "refresh_token": ["private-refresh"],
                    "client_id": [cfg.client_id],
                    "resource": [cfg.resource],
                }
            ],
        )

    def test_reused_refresh_token_is_retired(self):
        self.finish(self.start())
        self.client.refresh_token.return_value = self.client.fetch_token.return_value
        with (
            patch.object(connections.time, "time", return_value=time.time() + 301),
            patch.object(
                connections.ResourceClient, "client", return_value=self.client
            ),
        ):
            with self.assertRaises(RuntimeErrorCode):
                connections.credential(self.row, self.row.oauth.resource)
            self.claims.jti = "retired"
            self.assertEqual(self.op("status"), {"connected": False})
        self.client.refresh_token.assert_called_once()

    def test_incomplete_status_does_not_delete_grant(self):
        self.finish(self.start())
        self.claims.jti = "outage"
        with patch.dict(self.claims_doc, exp=None), self.assertRaises(ValueError):
            self.op("status")
        self.claims.jti = "recover"
        self.assertEqual(self.op("status"), {"connected": True})

    def test_reconnect_revokes_previous_grant(self):
        self.finish(self.start())
        self.claims.jti = "again"
        self.client.fetch_token.return_value.update(
            access_token="next", refresh_token="next-refresh"
        )
        self.finish(self.start())
        self.assertEqual(
            self.client.revoke_token.call_args.kwargs["token"], "private-refresh"
        )
        self.assertEqual(
            connections.credential(self.row, self.row.oauth.resource), "next"
        )

    def test_revocation_timeout_can_retry_but_never_use(self):
        self.finish(self.start())
        self.claims.jti = "disconnect"
        self.client.revoke_token.side_effect = [TimeoutError, MagicMock()]
        with patch.object(
            connections.ResourceClient, "client", return_value=self.client
        ):
            with self.assertRaises(TimeoutError):
                self.op("disconnect")
            with self.assertRaises(RuntimeErrorCode):
                connections.credential(self.row, self.row.oauth.resource)
            self.claims.jti = "query"
            self.assertFalse(self.op("status")["connected"])
            for jti in ("retry", "done"):
                self.claims.jti = jti
                self.assertFalse(self.op("disconnect")["connected"])
        self.assertEqual(self.client.revoke_token.call_count, 2)


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        from app.services.service_tool_gateway import registration

        root = self.enterContext(tempfile.TemporaryDirectory())
        self.output = Path(root) / "registration.json"
        issuer = "https://id.invalid"
        callback = "https://gateway.invalid/callback"
        self.register = lambda: registration.provision(issuer, callback, self.output)
        self.http = self.enterContext(
            patch.object(registration.httpx, "Client")
        ).return_value.__enter__.return_value
        self.metadata = {
            "issuer": issuer,
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
        }
        for name in (
            "authorization",
            "token",
            "revocation",
            "introspection",
            "registration",
        ):
            self.metadata[name + "_endpoint"] = issuer + "/oauth/" + name
        self.http.get.return_value.raise_for_status.return_value.json.return_value = (
            self.metadata
        )
        self.http.post.return_value.raise_for_status.return_value.json.return_value = {
            "client_id": "dynamic",
            "token_endpoint_auth_method": "none",
            "redirect_uris": [callback],
            "registration_access_token": "never-store",
        }

    def test_restart_reuses_public_client(self):
        self.assertEqual(self.register()["client_id"], "dynamic")
        self.assertEqual(self.register()["client_id"], "dynamic")
        self.http.post.assert_called_once()
        self.http.get.assert_called_once()
        self.assertNotIn("never-store", self.output.read_text())
        self.assertEqual(self.output.stat().st_mode & 0o077, 0)

    def test_registration_uncertain_requires_review(self):
        self.http.post.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.register()
        with self.assertRaises(ValueError):
            self.register()
        self.http.post.assert_called_once()

    def test_untrusted_metadata(self):
        for field, value in [
            ("issuer", "https://other.invalid"),
            ("token_endpoint", "https://other.invalid/token"),
            ("code_challenge_methods_supported", []),
        ]:
            with (
                patch.dict(self.metadata, {field: value}),
                self.assertRaises(ValueError),
            ):
                self.register()
        self.http.post.assert_not_called()

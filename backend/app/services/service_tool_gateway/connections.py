"""User-authorized resources for a single-host Service gateway.

Only hashes and encrypted OAuth material are persisted. Selection always
starts with the application/agent/subject grant, never a tool argument.
"""

import json
import os
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

import httpx
from authlib.integrations.httpx_client import OAuth2Client
from cryptography.fernet import Fernet
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from filelock import FileLock
from pydantic import BaseModel, ConfigDict

from app.runtime.database import RuntimeErrorCode
from app.runtime.oauth_source import private_value
from app.runtime.store import digest
from app.services.service_runs import identity

from .registration import validate_url

router = APIRouter(prefix="/v1/service-tools")
ALIASES = {"non1": "non1-workforce", "dios": "dios-platform"}


class ResourceClient(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    issuer: str
    resource: str
    client_id: str
    introspection_client_id: str
    secret_file: str
    gateway_secret_file: str | None = None
    endpoints: dict[str, str]
    callback: str
    return_url: str
    subject: str
    scope: str

    def client(self):
        for value in (self.issuer, self.resource, self.callback, self.return_url):
            validate_url(value)
        return OAuth2Client(
            self.client_id,
            scope=self.scope,
            redirect_uri=self.callback,
            timeout=6,
            trust_env=False,
            code_challenge_method="S256",
            token_endpoint_auth_method="none",
            revocation_endpoint_auth_method="none",
        )

    def endpoint(self, name):
        target = self.endpoints[name]
        origin = validate_url(self.issuer)
        url = validate_url(target)
        if (url.scheme, url.netloc) != (origin.scheme, origin.netloc):
            raise ValueError("endpoint outside trusted issuer")
        return target

    def verify(self, token):
        # An independent, resource-limited verifier. Never use OIDC UserInfo
        # with an access token intended for an MCP resource.
        require_token(token)
        with httpx.Client(timeout=6, trust_env=False) as http:
            result = (
                http.post(
                    self.endpoint("introspection"),
                    auth=(
                        self.introspection_client_id,
                        private_value(self.secret_file),
                    ),
                    data={"token": token["access_token"]},
                )
                .raise_for_status()
                .json()
            )
        if not isinstance(result.get("active"), bool):
            raise TypeError("invalid introspection response")
        if not result["active"]:
            raise HTTPException(403, "CONNECTION_REVOKED")
        exp = result.get("exp")
        if (
            type(exp) not in (int, float)
            or not 0 <= exp < 2**63
            or any(
                not isinstance(result.get(field), str) or not result[field]
                for field in ("iss", "sub", "client_id", "scope")
            )
            or not isinstance(result.get("aud"), (str, list))
            or not result["aud"]
            or (
                isinstance(result["aud"], list)
                and any(not isinstance(a, str) or not a for a in result["aud"])
            )
        ):
            raise ValueError("incomplete introspection response")
        if (
            result.get("sub") != self.subject
            or result.get("iss") != self.issuer
            or result.get("aud") not in (self.resource, [self.resource])
            or result.get("client_id") != self.client_id
            or result.get("exp", 0) <= time.time()
            or set(result.get("scope", "").split()) != set(self.scope.split())
        ):
            raise HTTPException(403, "CONNECTION_SUBJECT_MISMATCH")

    def revoke(self, client, token):
        client.revoke_token(
            self.endpoint("revocation"),
            token=token.get("refresh_token") or token["access_token"],
            token_type_hint="refresh_token"
            if token.get("refresh_token")
            else "access_token",
        ).raise_for_status()


def key(row):
    return digest(row.model_dump(mode="json"))


def directory():
    return Path(os.environ["DIOS_CONNECTION_STORE"])


def cipher():
    return Fernet(private_value(os.environ["DIOS_CONNECTION_KEY_FILE"]).encode())


@contextmanager
def store():
    root = directory()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.stat().st_mode & 0o077 or root.stat().st_uid != os.getuid():
        raise PermissionError("private connection directory required")
    with closing(sqlite3.connect(root / "connections.sqlite")) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY, owner TEXT, expires INTEGER, body BLOB)"
        )
        db.execute("DELETE FROM records WHERE expires <= ?", (int(time.time()),))
        yield db


def save(db, name, owner, value, expires):
    db.execute(
        "INSERT OR REPLACE INTO records VALUES(?,?,?,?)",
        (name, owner, expires, cipher().encrypt(json.dumps(value).encode())),
    )


def read(db, name):
    row = db.execute("SELECT body FROM records WHERE id=?", (name,)).fetchone()
    return json.loads(cipher().decrypt(row[0])) if row else None


def lock(owner):
    return FileLock(str(directory() / (owner + ".lock")), timeout=8)


def require_token(token):
    if (
        token.get("token_type", "").lower() != "bearer"
        or not isinstance(token.get("access_token"), str)
        or not token["access_token"]
        or not token["access_token"].isascii()
        or any(c.isspace() for c in token["access_token"])
        or int(token["expires_at"]) <= time.time()
    ):
        raise ValueError("invalid access token")


def current_token(owner, cfg, token, *, status=False):
    """Caller holds the owner lock. Only status introspects unexpired tokens."""
    if token["expires_at"] <= time.time() + 10:
        # A refresh token can be spent even when the response is lost.
        # Retire it before sending. Never replay an uncertain rotation.
        with store() as db:
            db.execute("DELETE FROM records WHERE id=?", (owner,))
        if not token.get("refresh_token"):
            raise HTTPException(403, "CONNECTION_REVOKED")
        with cfg.client() as client:
            updated = client.refresh_token(
                cfg.endpoint("token"),
                refresh_token=token["refresh_token"],
                # Omit scope to retain the original grant. Authlib otherwise
                # resends the configured order, which the issuer may normalize.
                scope=None,
                resource=cfg.resource,
            )
            if (
                not updated.get("refresh_token")
                or updated["refresh_token"] == token["refresh_token"]
            ):
                raise ValueError("refresh token not rotated")
            cfg.verify(updated)
            updated["deadline"] = token["deadline"]
            with store() as db:
                save(db, owner, owner, updated, token["deadline"])
            token = updated
    elif status:
        cfg.verify(token)
    return token


def credential(row, url):
    """Refresh only within the bound grant. The resource checks current rights."""
    cfg = row.oauth
    if url != cfg.resource:
        raise RuntimeErrorCode("OAUTH_RESOURCE_MISMATCH")
    owner = key(row)
    try:
        with lock(owner):
            with store() as db:
                token = read(db, owner)
            if not token:
                raise RuntimeErrorCode("MCP_CONNECTION_REQUIRED")
            token = current_token(owner, cfg, token)
            require_token(token)
            return token["access_token"]
    except RuntimeErrorCode:
        raise
    except Exception:  # noqa: BLE001 - never expose OAuth or storage errors
        raise RuntimeErrorCode("MCP_CONNECTION_UNAVAILABLE") from None


def select_row(path, claims, audience):
    from .policy import load

    app = identity.policy().applications.get(claims.app_id)
    if not app or app.issuer != claims.iss:
        raise HTTPException(403, "CONNECTION_DENIED")
    ref = app.agents.get(claims.agent_id, {}).get(claims.sub, {}).get(audience)
    row = load(path).bindings.get(ref)
    if (
        not row
        or not row.oauth
        or row.audience != audience
        or any(
            getattr(row, k) != getattr(claims, k)
            for k in ("iss", "sub", "app_id", "agent_id")
        )
    ):
        raise HTTPException(403, "CONNECTION_DENIED")
    return row


def retire(db, owner):
    # Move encrypted credentials out of the active slot in one transaction.
    db.execute(
        "UPDATE records SET id=? WHERE id=?", ("revoke:" + secrets.token_hex(24), owner)
    )


def drain_revocations(owner, cfg):
    """Under the binding lock, retry only RFC 7009 requests, never a tool write."""
    with store() as db:
        names = db.execute(
            "SELECT id FROM records WHERE owner=? AND id LIKE 'revoke:%'", (owner,)
        ).fetchall()
    for (name,) in names:
        with store() as db:
            old = read(db, name)
        if old:
            with cfg.client() as client:
                cfg.revoke(client, old)
            with store() as db:
                db.execute("DELETE FROM records WHERE id=?", (name,))


def operation(path, claims, audience, op):
    row = select_row(path, claims, audience)
    owner = key(row)
    cfg = row.oauth
    with store() as db:
        try:
            db.execute(
                "INSERT INTO records VALUES(?,?,?,?)",
                ("nonce:" + digest([claims.iss, claims.jti]), owner, claims.exp, b""),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "CONNECTION_REPLAY") from None
    with lock(owner):
        if op == "start":
            drain_revocations(owner, cfg)
        with store() as db:
            token = read(db, owner)
            if op == "start":
                verifier = secrets.token_urlsafe(48)
                with cfg.client() as client:
                    url, state = client.create_authorization_url(
                        cfg.endpoint("authorization"),
                        resource=cfg.resource,
                        code_verifier=verifier,
                        state=secrets.token_urlsafe(32),
                    )
                db.execute(
                    "DELETE FROM records WHERE owner=? AND id LIKE 'pending:%'",
                    (owner,),
                )
                save(
                    db,
                    "pending:" + digest(state),
                    owner,
                    {
                        "verifier": verifier,
                        "claims": claims.model_dump(),
                        "owner": owner,
                        "audience": audience,
                    },
                    int(time.time()) + 180,
                )
                return {"connected": bool(token), "authorization_url": url}
            if op == "disconnect":
                retire(db, owner)
                db.execute(
                    "DELETE FROM records WHERE owner=? AND id LIKE 'pending:%'",
                    (owner,),
                )
        if op == "disconnect":
            drain_revocations(owner, cfg)
        if op == "status" and token:
            try:
                current_token(owner, cfg, token, status=True)
            except HTTPException:
                with store() as db:
                    db.execute("DELETE FROM records WHERE id=?", (owner,))
                return {"connected": False}
            return {"connected": True}
        return {"connected": False}


def complete(path, state, code, issuer, error=None):
    name = "pending:" + digest(state)
    with store() as db:
        pending = read(db, name)
    if not pending:
        raise HTTPException(400, "CONNECTION_STATE_INVALID")
    with lock(pending["owner"]):
        with store() as db:
            if not db.execute("DELETE FROM records WHERE id=?", (name,)).rowcount:
                raise HTTPException(400, "CONNECTION_STATE_INVALID")
        claims = identity.Claims.model_validate(pending["claims"])
        row = select_row(path, claims, pending["audience"])
        cfg = row.oauth
        if key(row) != pending["owner"] or (
            issuer is not None and issuer != cfg.issuer
        ):
            raise HTTPException(403, "CONNECTION_DENIED")
        if error is not None:
            if code is not None or not error:
                raise HTTPException(400, "CONNECTION_CALLBACK_INVALID")
            if error != "access_denied":
                raise HTTPException(502, "CONNECTION_AUTHORIZATION_FAILED")
            # A denied renewal consumes only its pending request.
            validate_url(cfg.return_url)
            return cfg.return_url
        if not code or not code.strip():
            raise HTTPException(400, "CONNECTION_CALLBACK_INVALID")
        with cfg.client() as client:
            token = client.fetch_token(
                cfg.endpoint("token"),
                code=code,
                code_verifier=pending["verifier"],
                resource=cfg.resource,
                grant_type="authorization_code",
            )
            try:
                cfg.verify(token)
            except Exception:
                # A failed binding check must not leave a newly issued grant usable.
                with store() as db:
                    save(
                        db,
                        "revoke:" + secrets.token_hex(24),
                        pending["owner"],
                        token,
                        int(time.time()) + 28800,
                    )
                drain_revocations(pending["owner"], cfg)
                raise
            deadline = int(time.time()) + (
                28800 if token.get("refresh_token") else int(token["expires_in"])
            )
            token["deadline"] = deadline
            with store() as db:
                retire(db, pending["owner"])
                save(db, pending["owner"], pending["owner"], token, deadline)
        drain_revocations(pending["owner"], cfg)
        return cfg.return_url


class Input(BaseModel):
    thread_id: str
    run_id: str


@router.post("/connections/{agent_id}/{audience}/{op}")
def connection(request: Request, agent_id: str, audience: str, op: str, body: Input):
    if audience not in ALIASES or op not in {"start", "disconnect", "status"}:
        raise HTTPException(404)
    _, _, claims = identity.authenticate(
        request, agent_id, body.thread_id, body.run_id, f"connection.{audience}.{op}"
    )
    try:
        result = operation(
            request.app.state.service_tools_path, claims, ALIASES[audience], op
        )
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - never expose OAuth or storage errors
        raise HTTPException(503, "CONNECTION_UNAVAILABLE") from None


@router.get("/callback")
def callback(
    request: Request,
    state: str | None = None,
    code: str | None = None,
    iss: str | None = None,
    error: str | None = None,
):
    try:
        if not state or any(
            len(request.query_params.getlist(k)) > 1
            for k in ("state", "code", "iss", "error")
        ):
            raise HTTPException(400, "CONNECTION_CALLBACK_INVALID")
        url = complete(request.app.state.service_tools_path, state, code, iss, error)
        return RedirectResponse(
            url,
            303,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - never expose OAuth or storage errors
        raise HTTPException(502, "CONNECTION_EXCHANGE_FAILED") from None

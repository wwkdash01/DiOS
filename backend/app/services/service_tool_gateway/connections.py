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
from urllib.parse import urlsplit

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

router = APIRouter(prefix="/v1/service-tools")
ALIASES = {"non1": "non1-workforce", "dios": "dios-platform"}


class ResourceClient(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    issuer: str
    resource: str
    client_id: str
    secret_file: str
    callback: str
    return_url: str
    subject: str
    scope: str

    def client(self):
        for value in (self.issuer, self.resource, self.callback, self.return_url):
            parsed = urlsplit(value)
            if (
                not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.fragment
                or (
                    parsed.scheme != "https"
                    and not (
                        parsed.scheme == "http"
                        and parsed.hostname in {"127.0.0.1", "localhost"}
                    )
                )
            ):
                raise ValueError("invalid connection endpoint")
        return OAuth2Client(
            self.client_id,
            private_value(self.secret_file),
            scope=self.scope,
            redirect_uri=self.callback,
            timeout=6,
            trust_env=False,
            code_challenge_method="S256",
            token_endpoint_auth_method="client_secret_basic",
        )

    def endpoint(self, name):
        return self.issuer.rstrip("/") + "/protocol/openid-connect/" + name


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
        or not token.get("access_token")
        or int(token["expires_at"]) <= time.time()
    ):
        raise ValueError("invalid access token")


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
            if token["expires_at"] <= time.time() + 10:
                with cfg.client() as client:
                    updated = client.refresh_token(
                        cfg.endpoint("token"),
                        refresh_token=token["refresh_token"],
                        resource=cfg.resource,
                    )
                    require_token(updated)
                    updated.setdefault("refresh_token", token["refresh_token"])
                    with store() as db:
                        updated["deadline"] = token["deadline"]
                        save(db, owner, owner, updated, token["deadline"])
                    token = updated
            require_token(token)
            return token["access_token"]
    except RuntimeErrorCode:
        raise
    except Exception:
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
        with store() as db:
            token = read(db, owner)
            if op == "start":
                verifier = secrets.token_urlsafe(48)
                with cfg.client() as client:
                    url, state = client.create_authorization_url(
                        cfg.endpoint("auth"),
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
                    dict(
                        verifier=verifier,
                        claims=claims.model_dump(),
                        owner=owner,
                        audience=audience,
                    ),
                    int(time.time()) + 180,
                )
                return dict(connected=bool(token), authorization_url=url)
            if op == "disconnect":
                db.execute(
                    "DELETE FROM records WHERE owner=? AND id NOT LIKE 'nonce:%'",
                    (owner,),
                )
        if op == "disconnect" and token:
            with cfg.client() as client:
                response = client.revoke_token(
                    cfg.endpoint("revoke"),
                    token=token.get("refresh_token") or token["access_token"],
                )
                response.raise_for_status()
        if op == "status" and token:
            return dict(
                connected=bool(
                    token.get("refresh_token") or token["expires_at"] > time.time()
                )
            )
        return dict(connected=False)


def complete(path, state, code, issuer):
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
        with cfg.client() as client:
            token = client.fetch_token(
                cfg.endpoint("token"),
                code=code,
                code_verifier=pending["verifier"],
                resource=cfg.resource,
                grant_type="authorization_code",
            )
            require_token(token)
            info = client.get(cfg.endpoint("userinfo"))
            info.raise_for_status()
            if info.json().get("sub") != cfg.subject:
                client.revoke_token(
                    cfg.endpoint("revoke"),
                    token=token.get("refresh_token") or token["access_token"],
                )
                raise HTTPException(403, "CONNECTION_SUBJECT_MISMATCH")
            deadline = int(time.time()) + min(
                28800, int(token.get("refresh_expires_in") or token["expires_in"])
            )
            token["deadline"] = deadline
            with store() as db:
                save(db, key(row), key(row), token, deadline)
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
    except Exception:
        raise HTTPException(503, "CONNECTION_UNAVAILABLE") from None


@router.get("/callback")
def callback(request: Request, state: str, code: str, iss: str | None = None):
    try:
        url = complete(request.app.state.service_tools_path, state, code, iss)
        return RedirectResponse(
            url,
            303,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, "CONNECTION_EXCHANGE_FAILED") from None

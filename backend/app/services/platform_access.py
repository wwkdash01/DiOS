"""Human-only OAuth bindings and subtractive permissions over runtime principals."""

import asyncio
import base64
import json
import os
from pathlib import Path
from urllib.parse import quote_plus, urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import JSON, Integer, String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, mapped_column

from app.db import database
from app.runtime.database import RuntimeErrorCode
from app.runtime.oauth_source import OAuthSource, validate_provider
from app.runtime.store import digest


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Person(Strict):
    subject: str = Field(min_length=1)
    manage: bool = False
    runs: list[str] = []
    targets: dict[str, bool] = {}


class Directory(Strict):
    login_client_id: str = Field(min_length=1)
    web: dict
    mcp: dict
    clients: list[str]
    people: dict[str, Person]

    @model_validator(mode="after")
    def validate_directory(self):
        for provider in (self.web, self.mcp):
            validate_provider(provider)
        resource = urlsplit(self.mcp["audience"])
        if (
            self.web["issuer"] != self.mcp["issuer"]
            or self.web["audience"] == self.mcp["audience"]
            or self.login_client_id in self.clients
            or self.login_client_id in (self.web["client_id"], self.mcp["client_id"])
            or resource.scheme != "https"
            or not resource.hostname
            or resource.username
            or resource.query
            or resource.fragment
            or not resource.path.endswith("/api/os/runtime/mcp")
            or len({p.subject for p in self.people.values()}) != len(self.people)
        ):
            raise ValueError("Invalid platform access directory")
        return self

    @property
    def origin(self):
        return "https://" + urlsplit(self.mcp["audience"]).netloc


def directory():
    try:
        path = Path(os.environ["DIOS_PLATFORM_ACCESS_FILE"])
        if not path.is_absolute() or path.is_symlink() or path.stat().st_size > 131072:
            raise ValueError
        return Directory.model_validate_json(path.read_bytes())
    except (KeyError, OSError, ValueError, TypeError, RuntimeErrorCode):
        raise RuntimeErrorCode("AUTH_PROVIDER_UNAVAILABLE") from None


class Limits(Strict):
    enabled: bool = True
    runs: list[str]
    targets: dict[str, bool]


class Revision(database.Base):
    __tablename__ = "platform_access_revisions"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor: Mapped[str] = mapped_column(String(160))
    permissions: Mapped[dict] = mapped_column(JSON)


async def limits(config, pid):
    person = config.people[pid]
    key = digest([config.web["issuer"], person.subject, pid])
    async with database.async_session() as db:
        row = await db.scalar(
            select(Revision)
            .where(Revision.key == key)
            .order_by(Revision.version.desc())
            .limit(1)
        )
    if row is None:
        return key, 0, Limits(runs=person.runs, targets=person.targets)
    active = Limits.model_validate(row.permissions)
    active.runs = [r for r in active.runs if r in person.runs]
    active.targets = {
        t: write and person.targets[t]
        for t, write in active.targets.items()
        if t in person.targets
    }
    return key, row.version, active


def deny(code="AUTH_ACTION_DENIED"):
    raise RuntimeErrorCode(code)


def verify_resource(token, provider, claims):
    """An active introspection may expand audiences. Narrow it with the same JWT."""
    try:
        header, payload, signature = token.split(".")
        raw = json.loads(
            base64.b64decode(
                payload + "=" * (-len(payload) % 4), altchars=b"-_", validate=True
            )
        )
        aud = raw.get("aud")
        if (
            not header
            or not signature
            or aud not in (provider["audience"], [provider["audience"]])
            or raw.get("iss") != claims["issuer"]
            or raw.get("sub") != claims["subject"]
            or raw.get("azp", raw.get("client_id")) != claims["client_id"]
        ):
            deny("AUTH_UNAUTHENTICATED")
        # The JWT can only narrow the server-verified scope, never add authority.
        return [scope for scope in claims["scopes"] if scope in raw["scope"].split()]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        deny("AUTH_UNAUTHENTICATED")


class Identity:
    """Lives for one request. No operator fallback or bearer forwarding."""

    def __init__(self, request, kind):
        self.request = request
        self.kind = kind
        self.config = directory()
        self.snapshot = None

    async def check(self):
        config = directory()
        if config != self.config:
            deny("AUTH_PRINCIPAL_REVOKED")
        headers = self.request.headers
        try:
            (header,) = headers.getlist("authorization")
            scheme, token = header.split()
            if scheme.lower() != "bearer":
                raise ValueError
        except ValueError:
            deny("AUTH_UNAUTHENTICATED")
        web = self.kind == "web"
        provider = config.web if web else config.mcp
        if (
            web
            and self.request.method != "GET"
            and headers.getlist("origin") != [config.origin]
        ):
            deny("AUTH_ORIGIN_DENIED")
        # Authlib 1.9.10 constructs Basic directly. Encode only the wire credential.
        wire = dict(provider, client_id=quote_plus(provider["client_id"]))
        claims = await OAuthSource(wire).inspect_async(token)
        if claims["client_id"] not in (
            [config.login_client_id] if web else config.clients
        ):
            deny("AUTH_UNAUTHENTICATED")
        if web and "dios.console" not in claims["scopes"]:
            deny("AUTH_SCOPE_DENIED")
        if not web:
            claims["scopes"] = verify_resource(token, provider, claims)
        if not web and "dios.read" not in claims["scopes"]:
            deny("AUTH_SCOPE_DENIED")
        pid = next(
            (k for k, p in config.people.items() if p.subject == claims["subject"]),
            None,
        )
        if not pid:
            deny("AUTH_UNMAPPED")
        console = getattr(self.request.app.state, "runtime_console", None)
        catalog = console and await asyncio.to_thread(console.identity_provider)
        if not catalog:
            deny("AUTH_PROVIDER_UNAVAILABLE")
        doc = await asyncio.to_thread(catalog.document)
        row = doc["principals"].get(pid)
        if (
            not row
            or row["scope"] != console.scope
            or "upstream" in row
            or "source_refs" in row
        ):
            deny("AUTH_UNMAPPED")
        binding = catalog.binding(doc, pid, row)
        await asyncio.to_thread(catalog.current, binding)
        key, revision, active = await limits(config, pid)
        snapshot = (binding, key, revision, claims["client_id"], claims["scopes"])
        if not active.enabled or (self.snapshot and self.snapshot != snapshot):
            deny("AUTH_PRINCIPAL_REVOKED")
        self.snapshot = snapshot
        self.pid, self.active = pid, active
        self.manage = web and config.people[pid].manage
        self.can_write = web or "dios.configure" in claims["scopes"]
        self.console = console.for_principal(binding)
        self.console.credential_recheck = self.check
        return self

    async def change(self, pid, version, permissions):
        if not self.manage or pid == self.pid or pid not in self.config.people:
            deny()
        person = self.config.people[pid]
        if (
            person.manage
            or set(permissions.runs) - set(person.runs)
            or set(permissions.targets) - person.targets.keys()
            or any(
                write and not person.targets[t]
                for t, write in permissions.targets.items()
            )
        ):
            deny()
        key, current, _ = await limits(self.config, pid)
        if current != version:
            deny("VERSION_CONFLICT")
        await self.check()
        async with database.async_session() as db:
            db.add(
                Revision(
                    key=key,
                    version=version + 1,
                    actor=self.pid,
                    permissions=permissions.model_dump(),
                )
            )
            try:
                await db.commit()
            except IntegrityError:
                deny("VERSION_CONFLICT")
        return {"version": version + 1}

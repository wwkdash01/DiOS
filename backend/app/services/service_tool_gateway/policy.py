"""Bind server-selected Service identities to pinned E2AG MCP registrations."""

import hashlib
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from app.runtime.database import RuntimeErrorCode
from app.runtime.store import digest
from app.runtime.tool_catalog import FileToolCatalog, document
from app.services import e2ag
from app.services.e2ag_tool_gateway import authorize_mcp_request
from app.services.service_runs import identity

from .connections import ResourceClient
from .connections import credential as delegated_credential

Name = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_.-]{1,128}$")]
Fingerprint = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Resource(Strict):
    audience: Name
    description: str
    permission: Fingerprint


class Binding(Strict):
    app_id: str
    agent_id: str
    iss: str
    sub: str
    audience: Name
    token_file: str | None = None
    token_sha256: Fingerprint | None = None
    oauth: ResourceClient | None = None

    @model_validator(mode="after")
    def one_method(self):
        if self.oauth is not None:
            if self.token_file is not None or self.token_sha256 is not None:
                raise ValueError("ambiguous resource credential")
        elif not self.token_file or not self.token_sha256:
            raise ValueError("resource credential missing")
        return self

    allow: list[Fingerprint]


class Policy(Strict):
    version: Literal[1]
    allowed_hosts: list[str]
    catalog_file: str
    resources: dict[Name, Resource]
    bindings: dict[str, Binding]
    applications: dict[str, list[Fingerprint]]
    agents: dict[str, list[Fingerprint]]

    @model_validator(mode="after")
    def distinct(self):
        static = [v.token_sha256 for v in self.bindings.values() if not v.oauth]
        if len(set(static)) != len(static):
            raise ValueError("duplicate credentials")
        if (
            not Path(self.catalog_file).is_absolute()
            or not self.allowed_hosts
            or any("*" in h.split(":")[0] for h in self.allowed_hosts)
        ):
            raise ValueError("invalid service tool policy")
        return self


def load(path):
    return Policy.model_validate(document(path))


def credential(binding, token):
    path = Path(binding.token_file)
    if (
        not path.is_absolute()
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > 16384
    ):
        raise RuntimeErrorCode("CREDENTIAL_UNAVAILABLE")
    value = path.read_text("ascii").strip()
    if (
        not value
        or any(c.isspace() for c in value)
        or secrets.compare_digest(value, token)
        or not secrets.compare_digest(
            hashlib.sha256(value.encode()).hexdigest(), binding.token_sha256
        )
    ):
        raise RuntimeErrorCode("CREDENTIAL_UNAVAILABLE")
    return value


@dataclass(frozen=True)
class Target:
    grant: identity.Grant
    registration: dict
    resource: Resource
    credential: str = field(repr=False)
    gateway_secret_file: str | None = field(default=None, repr=False)

    @property
    def read_only(self):
        return self.registration["permission"]["action"] == "tool.read"


def authorize(policy, grant, name, token):
    if name not in grant.tools:
        raise RuntimeErrorCode("SERVICE_TOOL_NOT_ENABLED")
    resource = policy.resources.get(name)
    row = policy.bindings.get(grant.grant_ref)
    if (
        not row
        or not resource
        or resource.audience != grant.audience
        or any(
            getattr(row, k) != getattr(grant, k)
            for k in ("app_id", "agent_id", "iss", "sub", "audience")
        )
    ):
        raise RuntimeErrorCode("MCP_TOOL_NOT_GRANTED")
    reg = FileToolCatalog(policy.catalog_file).registration(name)
    url = urlsplit(reg["url"])
    if (
        reg["name"] != name
        or reg["approval_required"]
        or "policy_evaluator" in reg
        or "credential_ref" in reg
        or (
            url.scheme != "https"
            and url.hostname not in {"localhost", "127.0.0.1", "::1"}
        )
        or reg["input_schema"].get("type") != "object"
        or reg["input_schema"].get("additionalProperties") is not False
    ):
        raise RuntimeErrorCode("SERVICE_TOOL_UNSUPPORTED")
    permission = reg["permission"]
    if (
        permission.get("resource_kind") != "mcp_tool"
        or permission.get("resource_id") != grant.audience + "/" + name
    ):
        raise RuntimeErrorCode("MCP_TOOL_NOT_GRANTED")
    layers = {
        "caller": row.allow,
        "service": policy.applications.get(grant.app_id, []),
        "workload": policy.agents.get(grant.agent_id, []),
        "resource": [resource.permission],
    }
    expected = digest(permission)
    decision = e2ag.evaluate_work_permission(
        {k: [permission] if expected in v else [] for k, v in layers.items()},
        permission,
    )
    allowed, _ = authorize_mcp_request(
        "tools/call", {"name": name}, [name] if decision.permits_execution else []
    )
    if not allowed:
        raise RuntimeErrorCode("MCP_TOOL_NOT_GRANTED")
    value = (
        delegated_credential(row, reg["url"]) if row.oauth else credential(row, token)
    )
    return Target(
        grant,
        reg,
        resource,
        value,
        row.oauth.gateway_secret_file if row.oauth else None,
    )

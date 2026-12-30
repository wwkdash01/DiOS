"""Deployment-owned application admission. No user authority or execution grant."""

import asyncio
import hashlib
import time
import re
import secrets

from sqlalchemy import select

from app.config import settings
from app.models.tables import Agent
from app.runtime.database import RuntimeErrorCode
from app.runtime.principals import FilePrincipals
from app.runtime.store import identifier
from app.runtime.work_policy import FileWorkPolicy
from app.services.e2ag import evaluate_work_permission


class _ApplicationPrincipals(FilePrincipals):
    """Keep unknown or rotated backend tokens out of OAuth introspection."""

    def document(self):
        doc = super().document()
        doc.pop("oauth_intake", None)
        doc["principals"] = {
            key: row for key, row in doc["principals"].items()
            if "upstream" not in row and "source_refs" not in row
        }
        return doc


def _service_permission(permission):
    return permission["action"] == "service.connect" and permission["resource_kind"] == "agent_service"


def _service_grant(row, service):
    # Tokens authenticate the whole principal, even when only one target is requested.
    if row.get("objects") or row.get("principal_management") or row.get("object_publication"):
        raise RuntimeErrorCode("AUTH_ACTION_DENIED")
    for grant in row["profiles"].values():
        if grant["actions"] or not all(map(_service_permission, grant["permissions"])):
            raise RuntimeErrorCode("AUTH_ACTION_DENIED")
    return row["profiles"].get(service)


async def _binding(token, service):
    if (
        not isinstance(token, str)
        or not 1 <= len(token) <= 16384
        or not token.isascii()
        or secrets.compare_digest(token.encode(), settings.access_token.encode())
    ):
        raise RuntimeErrorCode("AUTH_UNAUTHENTICATED")
    try:
        # Resolve the catalog and service from one deployment policy snapshot.
        config = await asyncio.to_thread(FileWorkPolicy(settings.runtime_policy_file).configuration)
        provider = _ApplicationPrincipals(config["identity_catalog"])
        doc = await asyncio.to_thread(provider.document)
        hashed = hashlib.sha256(token.encode()).hexdigest()
        for pid, row in doc["principals"].items():
            if row.get("purpose") != "application":
                continue
            slot, = row["tokens"]
            if secrets.compare_digest(slot["sha256"], hashed):
                if not (settings.runtime_database_url and row["scope"] == settings.runtime_scope
                        and row["enabled"] and slot["enabled"] and row["revision"] > 1
                        and slot["not_before"] <= time.time() < min(slot["expires_at"], row["expires_at"])):
                    raise RuntimeErrorCode("AUTH_UNAUTHENTICATED")
                from app.runtime.principal_application import verify_active
                await verify_active(provider, doc, pid, row)
                principal = provider.binding(doc, pid, row)
                break
        else:
            principal = await asyncio.to_thread(provider.authenticate, token, settings.runtime_scope)
            row = await asyncio.to_thread(provider.current, principal)
        grant = _service_grant(row, service)
        target = deployment_target(config, service)
        if not grant or target not in grant["permissions"]:
            raise RuntimeErrorCode("AUTH_ACTION_DENIED")
        return dict(
            issuer=principal["issuer"],
            scope=principal["scope"],
            application_id=principal["id"],
            revision=principal["revision"],
            service=service,
            agent_id=target["resource_id"],
            profile_digest=target["resource_version"],
            policy_id=config["policy_id"],
        )
    except RuntimeErrorCode:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise RuntimeErrorCode("AUTH_PROVIDER_UNAVAILABLE") from None


def deployment_target(config, service):
    try:
        if (
            set(config) != {"version", "policy_id", "subject", "actor", "profiles", "identity_catalog"}
            or type(config["version"]) is not int
            or config["version"] != 1
        ):
            raise RuntimeErrorCode("AUTH_PROVIDER_UNAVAILABLE")
        for key in ("policy_id", "subject", "actor"):
            identifier(config[key])
        profile = config["profiles"].get(service)
        if not profile or set(profile) != {"profile_digest", "permissions"}:
            raise RuntimeErrorCode("AUTH_ACTION_DENIED")

        # Only the deployment can select an Agent. Never choose among alternatives
        # using the caller's permissions, or accept an Agent ID from the request.
        layers = profile["permissions"]
        targets = [row for row in layers["service"] if _service_permission(row)]
        if len(targets) != 1:
            raise RuntimeErrorCode("AUTH_ACTION_DENIED")
        target = targets[0]
        if (
            not re.fullmatch("[a-f0-9]{64}", profile["profile_digest"])
            or target["resource_version"] != profile["profile_digest"]
            or target["constraint_revision"] != config["policy_id"]
            or not evaluate_work_permission(layers, target).permits_execution
        ):
            raise RuntimeErrorCode("AUTH_ACTION_DENIED")
        return target
    except RuntimeErrorCode:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise RuntimeErrorCode("AUTH_PROVIDER_UNAVAILABLE") from None


async def authorize_application(db, token: str, service: str) -> dict:
    """Resolve a server-side service on each admission, before checking delegation."""
    binding = await _binding(token, service)
    await require_service(db, binding["agent_id"])
    return binding


async def require_service(db, expected):
    agent_id = await db.scalar(
        select(Agent.id).where(Agent.id == expected, Agent.mode == "service")
    )
    if agent_id != expected:
        raise RuntimeErrorCode("AUTH_ACTION_DENIED")

"""Pinned, deployment-owned resources for shared Service images."""

import asyncio
import hashlib
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    model_validator,
)

from app.config import settings
from app.runtime.adapter import LaunchSpec, Mount
from app.runtime.database import RuntimeErrorCode
from app.runtime.secret_provider import FileSecretMounts, validate_worker_mounts
from app.services import managed_runtime

Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")]


ToolName = Annotated[str, Field(pattern=r"^[\w.-]{1,64}$")]
SkillName = Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)]
RESERVED = {"load_skill", "dios_task_submit", "dios_task_get", "dios_task_list"}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Source(Strict):
    path: str
    sha256: str = Field(pattern="^[0-9a-f]{64}$")

    def verified(self) -> bytes:
        path = Path(self.path)
        if (
            not path.is_absolute()
            or path.resolve() != path
            or not path.is_file()
            or path.stat().st_size > 256 * 1024
        ):
            raise RuntimeErrorCode("SERVICE_SOURCE_INVALID")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != self.sha256:
            raise RuntimeErrorCode("SERVICE_SOURCE_CHANGED")
        return data


class Secret(Strict):
    ref: str = Field(min_length=1, max_length=256)
    version: Name


class Binding(Strict):
    profile_id: Name
    config: Source
    skills: dict[SkillName, Source] = Field(max_length=16)
    secret: Secret


class Catalog(Strict):
    version: Literal[1]
    agents: dict[Name, Binding]


class Template(Strict):
    provider: Literal["openai", "anthropic"]
    model: str = Field(min_length=1, max_length=128)
    base_url: HttpUrl
    tools: list[ToolName] = Field(default_factory=list, max_length=64)
    tool_limit: int = Field(default=64, ge=1, le=64)
    skills: list[SkillName] = Field(default_factory=list, max_length=16)
    tool_gateway: HttpUrl | None = None

    @model_validator(mode="after")
    def endpoints(self):
        if (
            bool(self.tools) != bool(self.tool_gateway)
            or len(self.tools) > self.tool_limit
        ):
            raise ValueError
        for url in (self.base_url, self.tool_gateway):
            if url and (url.username or url.password or url.query or url.fragment):
                raise ValueError
        if self.tool_gateway and self.tool_gateway.path != "/v1/service-tools/mcp":
            raise ValueError
        for names in (self.tools, self.skills):
            if len(set(names)) != len(names) or RESERVED.intersection(names):
                raise ValueError
        return self


def verify_skill(name: str, source: Source):
    data = source.verified()
    if len(data) > 65536:
        raise RuntimeErrorCode("SERVICE_SKILL_INVALID")
    lines = iter(data.decode("utf-8").splitlines())
    if next(lines, "").strip() != "---":
        raise RuntimeErrorCode("SERVICE_SKILL_INVALID")
    header = []
    for line in lines:
        if line.strip() == "---":
            break
        header.append(line)
    else:
        raise RuntimeErrorCode("SERVICE_SKILL_INVALID")
    metadata = yaml.safe_load("\n".join(header))
    if (
        not isinstance(metadata, dict)
        or metadata.get("name") != name
        or not isinstance(metadata.get("description"), str)
        or not metadata["description"].strip()
    ):
        raise RuntimeErrorCode("SERVICE_SKILL_INVALID")


@dataclass(frozen=True)
class Profile:
    binding: Binding
    config: Template
    digest: str


def read_profile(agent_id: str) -> Profile | None:
    location = os.environ.get("DIOS_SERVICE_PROFILES_FILE")
    if not location:
        return None
    try:
        path = Path(location)
        if (
            not path.is_absolute()
            or path.resolve() != path
            or not path.is_file()
            or path.stat().st_size > 1024 * 1024
        ):
            raise ValueError
        binding = Catalog.model_validate_json(path.read_bytes()).agents.get(agent_id)
        if binding is None:
            return None
        config = Template.model_validate_json(binding.config.verified())
        if set(binding.skills) != set(config.skills):
            raise RuntimeErrorCode("SERVICE_SKILLS_MISMATCH")
        for name, source in binding.skills.items():
            verify_skill(name, source)
        digest = hashlib.sha256(binding.model_dump_json().encode()).hexdigest()
        return Profile(binding, config, digest)
    except RuntimeErrorCode:
        raise
    except (ValueError, RuntimeError, OSError, yaml.YAMLError):
        raise RuntimeErrorCode("SERVICE_PROFILE_INVALID") from None


def checked_profile(agent, *, required=False) -> Profile | None:
    profile = read_profile(agent.id)
    if not profile:
        if required:
            raise RuntimeErrorCode("SERVICE_PROFILE_REQUIRED")
        return None
    if (
        agent.mode != "service"
        or agent.model != profile.config.model
        or agent.skills != profile.config.skills
        or agent.env
        or agent.mcp_config_path
        or agent.mcp_server_ids
    ):
        raise RuntimeErrorCode("SERVICE_PROFILE_MISMATCH")
    return profile


def _launch(agent, profile) -> LaunchSpec:
    base = managed_runtime.launch_spec("service", Path(agent.workspace_path), {})
    if (
        not re.fullmatch(r"sha256:[a-f0-9]{64}", base.image)
        or not settings.docker_network
        or base.network in {"host", "none", "bridge", "default"}
        or base.network.startswith("container:")
        or not settings.runtime_secrets_file
    ):
        raise RuntimeErrorCode("SERVICE_DEPLOYMENT_INVALID")
    binding = profile.binding
    mounts = [Mount(binding.config.path, "/opt/dios/agent.json")]
    mounts.extend(
        Mount(source.path, f"/opt/dios/skills/{name}/SKILL.md")
        for name, source in sorted(binding.skills.items())
    )
    vault = FileSecretMounts(settings.runtime_secrets_file, settings.runtime_scope)
    mounts.extend(
        vault.resolve(
            binding.profile_id,
            [dict(**binding.secret.model_dump(), target="/run/secrets/model_key")],
        )
    )
    validate_worker_mounts(mounts, base.user)
    spec = replace(
        base,
        command=("python", "-m", "dual_agent", "service"),
        environment={"HOME": "/tmp", "DIOS_SERVICE_PROFILE_DIGEST": profile.digest},
        mounts=tuple(mounts),
        host_aliases={},
    )
    spec.validate()
    return spec


async def launch(agent, *, expected_digest: str | None = None) -> LaunchSpec | None:
    profile = await asyncio.to_thread(
        checked_profile, agent, required=expected_digest is not None
    )
    if profile is None:
        return None
    if expected_digest is not None and expected_digest != profile.digest:
        raise RuntimeErrorCode("SERVICE_PROFILE_CHANGED")
    # FileSecretMounts may also resolve a pinned OpenBao reference.
    return await asyncio.to_thread(_launch, agent, profile)

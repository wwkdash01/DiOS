"""Managed Agent service configuration and health; lifecycle via RuntimeAdapter."""
import asyncio
import json
import logging
import os
import re
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.tables import Agent, AgentRuntime, LLMModel, McpServer
from app.runtime.database import RuntimeErrorCode
from app.services import managed_runtime
from app.services.http_internal import internal_client

logger = logging.getLogger(__name__)


def _legacy_only(agent_id):
    from app.runtime.work_policy import FileWorkPolicy

    if not settings.runtime_policy_file:
        return
    try:
        config = FileWorkPolicy(settings.runtime_policy_file).configuration()
        if type(config["version"]) is not int or config["version"] != 1:
            raise ValueError
        for profile in config["profiles"].values():
            for row in (profile, *profile.get("revisions", {}).values()):
                targets = [p for p in row["permissions"]["service"] if p["action"] == "service.connect"]
                if targets and (len(targets) != 1 or not targets[0]["resource_id"] or targets[0]["resource_id"] == agent_id):
                    raise ValueError
    except (ValueError, OSError, TypeError, AttributeError, KeyError, RecursionError):
        raise RuntimeErrorCode("SERVICE_LEGACY_DENIED") from None


async def _selected(agent, db):
    model = None
    if key := agent.model:
        rows = (await db.scalars(select(LLMModel).execution_options(populate_existing=True).where(
            (LLMModel.id == key) | (LLMModel.name == key) | (LLMModel.model == key)
        ).limit(2))).all()
        if len(rows) != 1 or (re.fullmatch("[0-9a-f]{12}", key) and rows[0].id != key):
            raise RuntimeErrorCode("SERVICE_MODEL_INVALID")
        model = rows[0]
    ids = agent.mcp_server_ids or []
    tools = (await db.scalars(select(McpServer).execution_options(populate_existing=True).where(McpServer.id.in_(ids)))).all() if ids else []
    if len(ids) != len(tools) or len({t.name or t.id for t in tools}) != len(ids):
        raise RuntimeErrorCode("SERVICE_TOOLS_INVALID")
    return model, tools


async def service_model(agent, db):
    model, _ = await _selected(agent, db)
    return model.model if model else ""


async def _sync_agent_workspace(agent: Agent, db: AsyncSession, *, selected=None) -> dict[str, str]:
    """为 Agent 的 workspace 生成 models.yaml 和 mcp_servers.json，返回环境变量 dict。"""
    await asyncio.to_thread(_legacy_only, agent.id)
    files = _workspace_files(*(selected or await _selected(agent, db)))
    workspace = Path(agent.workspace_path)
    workspace.mkdir(parents=True, exist_ok=True)
    # 业务凭据放最底层，系统 env 会覆盖同名 key（系统优先）
    env: dict[str, str] = {}
    for k, v in (agent.env or {}).items():
        if v is None:
            continue
        env[str(k)] = str(v)
    env.update({
        "AGENT_WORKSPACE": "/workspace",
        "LLM_MODELS_CONFIG_PATH": "/workspace/models.yaml",
        "DIOS_API": os.environ.get("DIOS_API_INTERNAL", "http://backend:8000"),
    })

    if agent.system_prompt:
        env["AGENT_SYSTEM_PROMPT"] = agent.system_prompt
    if "mcp_servers.json" in files:
        env["MCP_CONFIG_PATH"] = "/workspace/mcp_servers.json"
    else:
        env.pop("MCP_CONFIG_PATH", None)
    _check_workspace(workspace, files)
    for name, content in files.items():
        path = workspace / name
        if not path.exists():
            with open(path, "x", opener=lambda p, flags: os.open(p, flags, 0o600)) as out:
                out.write(content)

    # 确保共享目录存在：供 service/task 容器通过子挂载访问
    (settings.workspace_root / "skills").mkdir(parents=True, exist_ok=True)
    (settings.workspace_root / "cli").mkdir(parents=True, exist_ok=True)

    return env


def _workspace_files(llm, tools):
    models = {}
    if llm:
        models[llm.model] = {
            "provider": llm.provider or "openai",
            "model": llm.model,
            "base_url": llm.base_url,
            **({"api_key": llm.api_key} if llm.api_key else {}),
        }
    from app.services.mcp_config import servers_to_mcp_config

    files = {"models.yaml": yaml.dump({"models": models}, allow_unicode=True)}
    if tools:
        files["mcp_servers.json"] = json.dumps(servers_to_mcp_config(tools), ensure_ascii=False, indent=2)
    return files


def _check_workspace(workspace, files, *, require_files=False):
    if workspace.is_symlink():
        raise RuntimeErrorCode("SERVICE_WORKSPACE_REQUIRES_DRAIN")
    for name in ("models.yaml", "mcp_servers.json"):
        path = workspace / name
        if path.is_symlink() or (path.exists() and (not path.is_file() or name not in files or path.read_bytes() != files[name].encode())):
            raise RuntimeErrorCode("SERVICE_WORKSPACE_REQUIRES_DRAIN")
        if require_files and name in files and not path.is_file():
            raise RuntimeErrorCode("SERVICE_WORKSPACE_REQUIRES_DRAIN")


async def _health_check(url: str, retries: int = 20, interval: float = 1.0) -> bool:
    for _ in range(retries):
        try:
            async with internal_client(timeout=2) as client:
                if (await client.get(f"{url}/health")).status_code == 200:
                    return True
        except Exception:  # noqa: BLE001 - transient health observation
            pass
        await asyncio.sleep(interval)
    return False


async def ensure_running(agent_id: str, db: AsyncSession, *, call_id=None) -> str:
    from app.services.managed_admission import gate, validate_call
    if call_id:
        await validate_call(db, call_id, agent_id)
        return await _ensure_running(agent_id, db, call_id)
    async with gate(db):
        return await _ensure_running(agent_id, db)


async def _service_image(adapter, agent):
    choice = agent.service_image
    ref = settings.diagent_service_image
    if choice is not None:
        if (agent.mode != "service" or not isinstance(choice, dict) or not choice.get("ref")
                or choice["ref"] not in settings.service_images):
            raise RuntimeErrorCode("SERVICE_IMAGE_DENIED")
        ref = choice["ref"]
    if not callable(getattr(adapter, "local_image_id", None)) or not callable(getattr(adapter, "instance_image", None)):
        raise RuntimeErrorCode("SERVICE_IMAGE_UNSUPPORTED")
    image = await adapter.local_image_id(ref)
    if not image or (choice is not None and choice.get("id") != image):
        raise RuntimeErrorCode("SERVICE_IMAGE_CHANGED")
    return image


async def _ensure_running(agent_id: str, db: AsyncSession, call_id=None) -> str:
    from app.services.managed_admission import require_idle, validate_call
    runtime_handle = managed_runtime.handle("service", agent_id)
    async with managed_runtime.exclusive(runtime_handle):
        runtime = await db.get(AgentRuntime, agent_id)
        if runtime and runtime.container_id != runtime_handle:
            raise RuntimeErrorCode("LEGACY_RUNTIME_REQUIRES_DRAIN")
        agent = await db.get(Agent, agent_id, populate_existing=True)
        if not agent or not agent.workspace_path:
            raise ValueError("Agent workspace is required")
        await asyncio.to_thread(_legacy_only, agent_id)
        selected = await _selected(agent, db)
        workspace = Path(agent.workspace_path)
        files = _workspace_files(*selected)
        _check_workspace(workspace, files)
        adapter = managed_runtime.managed_adapter()
        image = await _service_image(adapter, agent)
        snapshot = (agent.mode, agent.service_image, agent.workspace_path, agent.env, agent.system_prompt)

        async def recheck(*, changing=False):
            await asyncio.to_thread(_legacy_only, agent_id)
            fresh = await db.get(Agent, agent_id, populate_existing=True)
            if not fresh or snapshot != (fresh.mode, fresh.service_image, fresh.workspace_path, fresh.env, fresh.system_prompt):
                raise RuntimeErrorCode("SERVICE_CONFIGURATION_CHANGED")
            if files != _workspace_files(*await _selected(fresh, db)):
                raise RuntimeErrorCode("SERVICE_CONFIGURATION_CHANGED")
            _check_workspace(workspace, files, require_files=current.alive and bool(agent.model or agent.mcp_server_ids))
            if await _service_image(adapter, fresh) != image:
                raise RuntimeErrorCode("SERVICE_IMAGE_CHANGED")
            if call_id:
                await validate_call(db, call_id, agent_id)
            if changing:
                await require_idle(db, agent_id, call_id)

        current = await adapter.observe(runtime_handle)
        await recheck()
        if current.state != "absent" and not current.process_instance:
            raise RuntimeErrorCode("PROCESS_CHANGED")
        if current.alive:
            if current.state != "running":
                raise RuntimeErrorCode("RUNTIME_NOT_READY")
            if await adapter.instance_image(runtime_handle, current.process_instance) != image:
                await recheck(changing=True)
                current = await adapter.stop(runtime_handle, expected=current.process_instance)
                if current.alive or current.state not in {"exited", "dead"}:
                    raise RuntimeErrorCode("RUNTIME_STOP_UNCONFIRMED")
        if not current.alive:
            if current.state not in {"absent", "exited", "dead"}:
                raise RuntimeErrorCode("RUNTIME_START_UNCONFIRMED")
            if current.state != "absent":
                await managed_runtime.retain_logs(runtime_handle, workspace, current.process_instance)
                await recheck(changing=True)
                await adapter.remove(runtime_handle, expected=current.process_instance)
            await recheck(changing=True)
            env = await _sync_agent_workspace(agent, db, selected=selected)
            # Persist intent before starting; an uncertain start remains inspectable.
            if runtime is None:
                runtime = AgentRuntime(agent_id=agent_id, container_id=runtime_handle, url="", status="starting")
                db.add(runtime)
            else:
                runtime.status = "starting"
            await db.commit()
            await recheck(changing=True)
            _check_workspace(workspace, files, require_files=True)
            current = await adapter.start(runtime_handle, managed_runtime.launch_spec("service", workspace, env, image_id=image))
        url = await adapter.endpoint(runtime_handle, 8000)
        if runtime is None:
            runtime = AgentRuntime(agent_id=agent_id, container_id=runtime_handle, url=url, status="starting")
            db.add(runtime)
        healthy = await _health_check(url)
        await recheck(changing=not healthy)
        if await adapter.instance_image(runtime_handle, current.process_instance) != image:
            raise RuntimeErrorCode("SERVICE_IMAGE_CHANGED")
        runtime.url, runtime.status = url, "running" if healthy else "error"
        await db.commit()
        await recheck(changing=not healthy)
        if not healthy:
            observed = await adapter.stop(runtime_handle, expected=current.process_instance)
            if observed.alive or observed.state not in {"exited", "dead"}:
                raise RuntimeErrorCode("RUNTIME_STOP_UNCONFIRMED")
            await managed_runtime.retain_logs(runtime_handle, Path(agent.workspace_path), observed.process_instance)
            raise RuntimeErrorCode("RUNTIME_HEALTH_FAILED")
        return url


async def stop_agent(agent_id: str, db: AsyncSession) -> None:
    from app.services.managed_admission import assert_not_restoring
    await assert_not_restoring(db)
    runtime_handle = managed_runtime.handle("service", agent_id)
    async with managed_runtime.exclusive(runtime_handle):
        runtime = await db.get(AgentRuntime, agent_id)
        if not runtime:
            return
        if runtime.container_id != runtime_handle:
            raise RuntimeErrorCode("LEGACY_RUNTIME_REQUIRES_DRAIN")
        adapter = managed_runtime.managed_adapter()
        observed = await adapter.stop(runtime_handle, grace_seconds=10)
        if observed.alive or observed.state not in {"absent", "exited", "dead"}:
            raise RuntimeErrorCode("RUNTIME_STOP_UNCONFIRMED")
        agent = await db.get(Agent, agent_id)
        if observed.state != "absent" and agent and agent.workspace_path:
            await managed_runtime.retain_logs(runtime_handle, Path(agent.workspace_path), observed.process_instance)
        if observed.state != "absent":
            await adapter.remove(runtime_handle, expected=observed.process_instance)
        await db.delete(runtime)
        await db.commit()

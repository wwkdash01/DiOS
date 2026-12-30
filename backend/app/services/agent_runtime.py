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
        rows = (await db.scalars(select(LLMModel).where(
            (LLMModel.id == key) | (LLMModel.name == key) | (LLMModel.model == key)
        ).limit(2))).all()
        if len(rows) != 1 or (re.fullmatch("[0-9a-f]{12}", key) and rows[0].id != key):
            raise RuntimeErrorCode("SERVICE_MODEL_INVALID")
        model = rows[0]
    ids = agent.mcp_server_ids or []
    tools = (await db.scalars(select(McpServer).where(McpServer.id.in_(ids)))).all() if ids else []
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
        return await _ensure_running(agent_id, db)
    async with gate(db):
        return await _ensure_running(agent_id, db)


async def _ensure_running(agent_id: str, db: AsyncSession) -> str:
    runtime_handle = managed_runtime.handle("service", agent_id)
    async with managed_runtime.exclusive(runtime_handle):
        runtime = await db.get(AgentRuntime, agent_id)
        if runtime and runtime.container_id != runtime_handle:
            raise RuntimeErrorCode("LEGACY_RUNTIME_REQUIRES_DRAIN")
        agent = await db.get(Agent, agent_id)
        if not agent or not agent.workspace_path:
            raise ValueError("Agent workspace is required")
        await asyncio.to_thread(_legacy_only, agent_id)
        if agent.service_image is not None:
            raise RuntimeErrorCode("SERVICE_IMAGE_NOT_ENABLED")
        selected = await _selected(agent, db)
        workspace = Path(agent.workspace_path)
        files = _workspace_files(*selected)
        _check_workspace(workspace, files)
        adapter = managed_runtime.managed_adapter()
        current = await adapter.observe(runtime_handle)
        if current.alive:
            await asyncio.to_thread(_legacy_only, agent_id)
            _check_workspace(workspace, files, require_files=bool(agent.model or agent.mcp_server_ids))
            if current.state != "running":
                raise RuntimeErrorCode("RUNTIME_NOT_READY")
            url = await adapter.endpoint(runtime_handle, 8000)
        else:
            if current.state not in {"absent", "exited", "dead"}:
                raise RuntimeErrorCode("RUNTIME_START_UNCONFIRMED")
            if current.state != "absent":
                await managed_runtime.retain_logs(runtime_handle, Path(agent.workspace_path), current.process_instance)
                await adapter.remove(runtime_handle)
            env = await _sync_agent_workspace(agent, db, selected=selected)
            # Persist intent before starting; an uncertain start remains inspectable.
            if runtime is None:
                runtime = AgentRuntime(agent_id=agent_id, container_id=runtime_handle, url="", status="starting")
                db.add(runtime)
            else:
                runtime.status = "starting"
            await db.commit()
            await asyncio.to_thread(_legacy_only, agent_id)
            _check_workspace(workspace, files, require_files=True)
            current = await adapter.start(runtime_handle, managed_runtime.launch_spec("service", Path(agent.workspace_path), env))
            url = await adapter.endpoint(runtime_handle, 8000)
        if runtime is None:
            runtime = AgentRuntime(agent_id=agent_id, container_id=runtime_handle, url=url, status="starting")
            db.add(runtime)
        healthy = await _health_check(url)
        runtime.url, runtime.status = url, "running" if healthy else "error"
        await db.commit()
        if not healthy:
            observed = await adapter.stop(runtime_handle)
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
        await adapter.remove(runtime_handle)
        await db.delete(runtime)
        await db.commit()

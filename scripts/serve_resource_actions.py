"""Isolated resource actions using real Console routes and disposable local sources."""

import argparse
import os
import re
import secrets
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]


def source(root):
    """Build a bare, single-file fixture. No worktree or configured remote is used."""
    repo = root / "sample.git"
    os.environ.update(
        GIT_ALLOW_PROTOCOL="file",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
    )
    subprocess.run(
        ["git", "init", "--bare", "--quiet", "--initial-branch=main", repo], check=True
    )
    content = b"---\nname: local-sample\ndescription: Check a local sample.\n---\nCheck the sample.\n"
    data = (
        b"commit refs/heads/main\ncommitter Fixture <sample@example.invalid> 1700000000 +0000\ndata 6\nsample\n"
        b"M 100644 inline SKILL.md\ndata "
        + str(len(content)).encode()
        + b"\n"
        + content
        + b"\ndone\n"
    )
    subprocess.run(
        ["git", "-C", repo, "fast-import", "--quiet"], input=data, check=True
    )
    return repo.as_uri()


def create(root, dist, port):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    url = source(root)
    os.environ.update(
        DIOS_DATABASE_URL="sqlite+aiosqlite:///" + str(root / "catalog.sqlite"),
        DIOS_WORKSPACE_ROOT=str(root / "workspace"),
        NO_PROXY="127.0.0.1,localhost",
    )
    from app.api.os import mcp_registry, mcp_servers, models, run_schedules, skills
    from app.config import settings
    from app.db.database import engine, init_db
    from test_runtime_principals import PrincipalTests

    fixture = PrincipalTests()
    mcp_registry._REGISTRY_URL = f"http://127.0.0.1:{port}/fixture/servers"

    @asynccontextmanager
    async def lifespan(app):
        await fixture.asyncSetUp()
        try:
            settings.access_token = secrets.token_urlsafe(32)
            fixture.directory["principals"]["b"]["profiles"] = {}
            fixture.save()
            for module in (models, mcp_registry, mcp_servers, skills, run_schedules):
                fixture.app.include_router(module.router, prefix="/api/os")
            await init_db()
            for role, value in {
                "operator": settings.access_token,
                "a": fixture.tokens["a"],
                "b": fixture.tokens["b"],
            }.items():
                path = root / (role + ".token")
                path.write_text(value)
                path.chmod(0o600)
            (root / "ready").touch()
            yield
        finally:
            (root / "ready").unlink(missing_ok=True)
            for token in root.glob("*.token"):
                token.unlink()
            await engine.dispose()
            await fixture.asyncTearDown()

    app = FastAPI(lifespan=lifespan)

    @app.get("/fixture/servers")
    async def registry(search: str):
        server = {
            "name": "example/demo-mcp",
            "version": "1.0.0",
            "description": "Local resource",
            "remotes": [
                {"type": "streamable-http", "url": f"http://127.0.0.1:{port}/unused"}
            ],
        }
        return {"servers": [{"server": server}] if search == "demo" else []}

    @app.middleware("http")
    async def local(request: Request, call_next):
        path = request.url.path.removeprefix("/dios")
        if path == "/api/auth/status":
            return Response(
                '{"access_token_required":true}', media_type="application/json"
            )
        if path.startswith("/api/os/"):
            if (root / "disable-a").exists() and fixture.directory["principals"]["a"][
                "enabled"
            ]:
                fixture.directory["principals"]["a"]["enabled"] = False
                fixture.save()
            if request.method != "GET":
                if path == "/api/os/skills/import-git" and request.method == "POST":
                    if await request.json() != {"url": url}:
                        return Response(status_code=400)
                elif request.method not in ("POST", "PUT") or not re.fullmatch(
                    r"/api/os/(models|skills|mcp-servers)(/[a-f0-9]+)?", path
                ):
                    return Response(status_code=405)
            request.scope["path"] = path
        return await call_next(request)

    app.mount("/dios", StaticFiles(directory=dist, html=True))
    app.mount("/", lambda scope, receive, send: fixture.app(scope, receive, send))
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--port", default=13479, type=int)
    args = parser.parse_args()
    uvicorn.run(
        create(args.root.resolve(), args.dist, args.port),
        host="127.0.0.1",
        port=args.port,
        log_level="warning",
    )

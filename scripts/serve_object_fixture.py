"""Loopback Console for exact object grants, lifecycle and source changes."""

import argparse
from contextlib import asynccontextmanager
import os
from pathlib import Path
import secrets
import sys

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]


def create(options):
    root = options.root
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.environ.update(DIOS_DATABASE_URL="sqlite+aiosqlite:///" + str(root / "console.sqlite"),
                      DIOS_WORKSPACE_ROOT=str(root / "workspace"), DIOS_RUNTIME_SCOPE="one",
                      DIOS_MANAGED_RUNTIME_LOCK_DIR=str(root / "locks"), DIOS_DOCKER_NETWORK="none",
                      DIOS_SHARED_CLI_ROOT=str(root / "cli"))
    os.environ.pop("DIOS_IMAGE_ADMISSION_FILE", None)
    from app.api.os import (agents, application_contracts, configuration_studio, events, models,
                            mcp_servers, technical_releases)
    from app.config import settings
    from app.db.database import engine, init_db
    from test_runtime_principals import PrincipalTests

    f = PrincipalTests()

    @asynccontextmanager
    async def lifespan(app):
        await f.asyncSetUp()
        try:
            settings.access_token = secrets.token_urlsafe(32)
            for router in (agents, application_contracts, configuration_studio, events, models, mcp_servers, technical_releases):
                f.app.include_router(router.router, prefix="/api/os")
            await init_db()
            f.directory["principals"]["a"]["object_publication"] = {"max_bytes":1024}
            f.directory["principals"]["c"]["scope"] = "other"
            f.save()
            for role, token in dict(operator=settings.access_token, **f.tokens).items():
                path = root / (role + ".token")
                path.write_text(token)
                path.chmod(0o600)
            (root / "ready").touch()
            yield
        finally:
            (root / "ready").unlink(missing_ok=True)
            for path in root.glob("*.token"):
                path.unlink()
            await engine.dispose()
            await f.asyncTearDown()

    app = FastAPI(lifespan=lifespan)

    @app.middleware("http")
    async def proxy(request: Request, call_next):
        path = request.url.path.removeprefix("/dios")
        if path == "/api/auth/status":
            return Response('{"access_token_required":true}', media_type="application/json")
        if path.startswith("/api/os/"):
            if request.method != "GET" and not path.startswith("/api/os/runtime/"):
                return Response(status_code=405)
            request.scope["path"] = path
        return await call_next(request)

    app.mount("/dios", StaticFiles(directory=options.dist, html=True))
    app.mount("/", lambda scope, receive, send: f.app(scope, receive, send))
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--dist", required=True, type=Path)
    parser.add_argument("--port", type=int, default=13504)
    args = parser.parse_args()
    args.root = args.root.resolve()
    uvicorn.run(create(args), host="127.0.0.1", port=args.port, log_level="warning")

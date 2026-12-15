"""Loopback profile and resource catalog with disposable identities and no Worker."""

import argparse
from contextlib import asynccontextmanager
import os
import re
from pathlib import Path
import secrets
import sys

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]


def create(root: Path, dist: Path | None):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.environ["DIOS_DATABASE_URL"] = "sqlite+aiosqlite:///" + str(root / "catalog.sqlite")
    os.environ["DIOS_WORKSPACE_ROOT"] = str(root / "workspace")
    from app.api.os import agents, application_contracts, mcp_servers, models, run_schedules, skills
    from app.config import settings
    from app.db.database import engine, init_db
    from test_runtime_principals import PrincipalTests

    fixture = PrincipalTests()

    @asynccontextmanager
    async def lifespan(app):
        await fixture.asyncSetUp()
        try:
            settings.access_token = secrets.token_urlsafe(32)
            fixture.directory["principals"]["b"]["profiles"] = {}
            fixture.save()
            for router in (application_contracts, agents, models, mcp_servers, run_schedules, skills):
                fixture.app.include_router(router.router, prefix="/api/os")
            await init_db()
            for role, token in (("operator", settings.access_token),
                                ("permitted", fixture.tokens["a"]),
                                ("restricted", fixture.tokens["b"])):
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
            await fixture.asyncTearDown()

    app = FastAPI(lifespan=lifespan)

    @app.middleware("http")
    async def local_catalog(request: Request, call_next):
        path = request.url.path.removeprefix("/dios")
        if path == "/api/auth/status":
            return Response('{"access_token_required":true}', media_type="application/json")
        if path.startswith("/api/os/"):
            # The production middleware expects the proxy to remove /dios.
            if request.method != "GET":
                if not re.fullmatch(r"/api/os/(agents|models|mcp-servers|skills)(/[a-f0-9]+)?", path):
                    return Response(status_code=405)
                if request.method in {"POST", "PUT"}:
                    body = await request.json()
                    if body.get("workspace_path") and not Path(body["workspace_path"]).resolve().is_relative_to(root):
                        return Response(status_code=400)
                    if path.startswith("/api/os/skills") and "name" in body:
                        if not re.fullmatch(r"[a-z0-9-]+", body["name"]):
                            return Response(status_code=400)
            request.scope["path"] = path
        return await call_next(request)

    if dist:
        app.mount("/dios", StaticFiles(directory=dist, html=True))
    app.mount("/", lambda scope, receive, send: fixture.app(scope, receive, send))
    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--port", type=int, default=13349)
    parser.add_argument("--dist", type=Path, help="Built frontend/dist for browser checks")
    args = parser.parse_args()
    uvicorn.run(create(args.root.resolve(), args.dist), host="127.0.0.1", port=args.port,
                log_level="warning")

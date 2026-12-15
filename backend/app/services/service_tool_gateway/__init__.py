"""Install the optional Service MCP gateway before application startup."""

import os
from contextlib import asynccontextmanager

from starlette.routing import Route


def install_gateway(app, config_path=None):
    path = config_path or os.environ.get("DIOS_SERVICE_TOOLS_FILE")
    if not path:
        return
    from .gateway import Gateway

    from .connections import router

    app.state.service_tools_path = path
    app.include_router(router)
    gateway = Gateway(path)
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with original(application) as state, gateway.manager.run():
            yield state

    app.router.lifespan_context = lifespan
    app.router.routes.append(
        Route("/v1/service-tools/mcp", gateway, methods=["GET", "POST", "DELETE"])
    )

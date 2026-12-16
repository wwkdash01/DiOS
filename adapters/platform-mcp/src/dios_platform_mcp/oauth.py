"""In-process OAuth resource. Never calls the bearer-binding adapter."""

import asyncio
from contextlib import suppress
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .common import ID, result, tool
from .control_schemas import TOOLS

WRITE = "dios_configure_agent"
PUBLIC = [t for t in TOOLS if t.name != "dios_cancel_task"] + [
    tool("dios_get_run", "Read an authorized execution summary.", {"run_id": ID})
]
VALIDATORS = {t.name: Draft202012Validator(t.inputSchema) for t in PUBLIC}


class Resource:
    def __init__(self, config, authenticate, execute, failure):
        self.authenticate = authenticate
        self.failure = failure
        self.config = config
        resource = urlsplit(config.mcp["audience"])
        self.path = "/.well-known/oauth-protected-resource" + resource.path
        self.metadata = {
            "resource": config.mcp["audience"],
            "authorization_servers": [config.mcp["issuer"]],
            "scopes_supported": ["dios.read", "dios.configure"],
            "bearer_methods_supported": ["header"],
        }
        server = Server("dios-platform", version="1.0.0")
        self.manager = StreamableHTTPSessionManager(
            server,
            stateless=True,
            json_response=True,
            max_request_body_size=65536,
            security_settings=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=[resource.netloc],
                allowed_origins=[],
            ),
        )

        @server.list_tools()
        async def tools():
            user = server.request_context.request.scope["platform_identity"]
            return [t for t in PUBLIC if t.name != WRITE or user.can_write]

        async def call(request):
            user = server.request_context.request.scope["platform_identity"]
            name = request.params.name
            args = request.params.arguments or {}
            try:
                if name not in VALIDATORS or not VALIDATORS[name].is_valid(args):
                    output = result({"error": "INVALID_ARGUMENTS"}, True)
                else:
                    output = result(await execute(user, name, args))
            except failure as exc:
                output = result({"error": exc.code}, True)
            except Exception:  # noqa: BLE001 - do not serialize upstream exceptions
                output = result({"error": "UPSTREAM_UNCONFIRMED"}, True)
            return types.ServerResult(output)

        server.request_handlers[types.CallToolRequest] = call

    def routes(self):
        async def metadata(request):
            return JSONResponse(self.metadata)

        return [
            Route(self.path, metadata),
            Route("/api/os/runtime/mcp", self, methods=["GET", "POST", "DELETE"]),
        ]

    async def __call__(self, scope, receive, send):
        request = Request(scope)
        try:
            user = self.authenticate(request, "mcp")
            if user.config.mcp != self.config.mcp:
                raise self.failure("AUTH_PROVIDER_UNAVAILABLE")
            scope["platform_identity"] = await user.check()
        except self.failure as exc:
            status = 401
            if exc.code == "AUTH_PROVIDER_UNAVAILABLE":
                status = 503
            elif exc.code in {
                "AUTH_SCOPE_DENIED",
                "AUTH_UNMAPPED",
                "AUTH_ACTION_DENIED",
            }:
                status = 403
            headers = {"Cache-Control": "no-store"}
            if status in (401, 403):
                headers["WWW-Authenticate"] = (
                    f'Bearer resource_metadata="{self.config.origin}{self.path}"'
                )
            return await JSONResponse({"error": exc.code}, status, headers=headers)(
                scope, receive, send
            )

        async def no_store(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).append(
                    (b"cache-control", b"no-store")
                )
            await send(message)

        if "x-workbench-page-call" not in request.headers:
            return await self.manager.handle_request(scope, receive, no_store)

        consumed = asyncio.Event()

        async def body():
            message = await receive()
            if message["type"] == "http.request" and not message.get("more_body"):
                consumed.set()
            return message

        async def monitor():
            await consumed.wait()
            if (await receive())["type"] == "http.disconnect":
                scope["platform_disconnected"] = True

        watcher = asyncio.create_task(monitor())
        try:
            await self.manager.handle_request(scope, body, no_store)
        finally:
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher

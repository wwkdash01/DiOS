"""Single-purpose MCP endpoint with stateless, rotatable bearer bindings."""

import argparse
import asyncio
import hashlib
import json
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from jsonschema import Draft202012Validator
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .api import TOOLS, execute
from .common import Denied, result
from .controls import enabled

NAME = "dios-platform"
VALIDATORS = {t.name: Draft202012Validator(t.inputSchema) for t in TOOLS}


def read(path, limit=16384):
    p = Path(path)
    if not p.is_absolute() or p.is_symlink() or not p.is_file():
        raise ValueError
    with p.open("rb") as f:
        data = f.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError
    return data


def resolve(config, token):
    doc = json.loads(read(config, 131072))
    if not token or doc["version"] != 1 or doc["audience"] != NAME:
        raise ValueError
    digest = hashlib.sha256(token.encode()).hexdigest()
    (row,) = [
        r for r in doc["bindings"] if secrets.compare_digest(r["token_sha256"], digest)
    ]
    if row["enabled"] is not True or not time.time() < row["expires_at"] < float("inf"):
        raise ValueError
    raw = read(row["upstream_token_file"])
    if not secrets.compare_digest(
        hashlib.sha256(raw).hexdigest(), row["upstream_token_sha256"]
    ):
        raise ValueError
    upstream = raw.decode().strip()
    if (
        not upstream
        or secrets.compare_digest(upstream, token)
        or any(c.isspace() for c in upstream)
    ):
        raise ValueError
    return doc["upstream_url"], row, upstream


def make_server(config, token_file=None):
    server = Server(NAME, version="0.1.0")

    @server.list_tools()
    async def tools():
        if token_file is None:
            _, binding = server.request_context.request.scope["mcp_binding"]
        else:
            binding = resolve(config, read(token_file).decode().strip())
        return [t for t in TOOLS if enabled(binding[1], t.name)]

    async def call(name, arguments):
        try:
            if name not in VALIDATORS or not VALIDATORS[name].is_valid(arguments):
                raise Denied("INVALID_ARGUMENTS")
            if token_file is None:
                scope = server.request_context.request.scope
                token, binding = scope["mcp_binding"]
            else:
                token = read(token_file).decode().strip()
                binding = resolve(config, token)

            def check():
                if resolve(config, token) != binding:
                    raise Denied("BINDING_CHANGED")

            check()
            data = await execute(binding, name, dict(arguments), check)
            check()
            output = result(data)
            if any(secret in output.content[0].text for secret in (token, binding[2])):
                raise Denied("UNSAFE_OUTPUT")
            return output
        except Denied as exc:
            return result(exc.data, True)
        except Exception:
            # Never include validation payloads, upstream bodies, URLs or exceptions.
            return result({"error": "UPSTREAM_UNCONFIRMED"}, True)

    # Discovery depends on the current binding; avoid a process-wide tool cache.
    async def dispatch(request):
        value = await call(request.params.name, request.params.arguments or {})
        return types.ServerResult(value)

    server.request_handlers[types.CallToolRequest] = dispatch
    return server


def create_app(config):
    manager = StreamableHTTPSessionManager(
        make_server(config),
        stateless=True,
        json_response=True,
        max_request_body_size=65536,
        security_settings=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["127.0.0.1:*", "localhost:*"],
            allowed_origins=[],
        ),
    )

    class Endpoint:
        async def __call__(self, scope, receive, send):
            try:
                (header,) = Request(scope).headers.getlist("authorization")
                scheme, token = header.split()
                if scheme.lower() != "bearer":
                    raise ValueError
                scope["mcp_binding"] = token, resolve(config, token)
            except (ValueError, TypeError, KeyError, OSError):
                return await JSONResponse(
                    {"error": "ACCESS_DENIED"},
                    status_code=401,
                    headers={"Cache-Control": "no-store", "WWW-Authenticate": "Bearer"},
                )(scope, receive, send)

            async def no_store(message):
                if message["type"] == "http.response.start":
                    message["headers"] = [
                        *message.get("headers", []),
                        (b"cache-control", b"no-store"),
                    ]
                await send(message)

            await manager.handle_request(scope, receive, no_store)

    @asynccontextmanager
    async def lifespan(app):
        async with manager.run():
            yield

    return Starlette(
        routes=[Route("/mcp", Endpoint(), methods=["GET", "POST", "DELETE"])],
        lifespan=lifespan,
    )


async def stdio(config, token_file):
    resolve(config, read(token_file).decode().strip())
    server = make_server(config, token_file)
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--port", type=int, default=13189)
    parser.add_argument("--stdio-token-file", type=Path)
    args = parser.parse_args()
    if args.stdio_token_file:
        asyncio.run(stdio(args.config, args.stdio_token_file))
    else:
        import uvicorn

        uvicorn.run(
            create_app(args.config), host="127.0.0.1", port=args.port, access_log=False
        )


if __name__ == "__main__":
    main()

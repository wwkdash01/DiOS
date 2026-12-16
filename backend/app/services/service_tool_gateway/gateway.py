"""Stateless MCP ingress for active managed Service calls."""

import asyncio
import json
import logging

import anyio
from fastapi import HTTPException
from jsonschema import Draft202012Validator
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy import update
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.db import database
from app.runtime.database import RuntimeErrorCode
from app.runtime.mcp_tool_transport import McpHttpTransport
from app.runtime.oauth_source import private_value
from app.runtime.store import digest, encoded
from app.services.service_runs import identity

from .audit import ServiceToolEvent
from .connections import ALIASES
from .policy import authorize, load


def failure(code):
    return types.CallToolResult(
        isError=True,
        content=[types.TextContent(type="text", text=json.dumps({"error": code}))],
    )


def verify_result(target, token, result):
    raw = encoded(result)
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("content"), list)
        or type(result.get("isError", False)) is not bool
        or not Draft202012Validator(target.registration["result_schema"]).is_valid(
            result
        )
        or token.encode() in raw
        or target.credential.encode() in raw
    ):
        raise RuntimeErrorCode("TOOL_RESULT_INVALID")
    return types.CallToolResult.model_validate(result)


async def claim_page(turn, event):
    # A second write must not silently fall back to direct handling.
    async with database.async_session() as db:
        intent = await db.get(identity.FollowIntent, turn.call_id)
        if not intent:
            return {}
        if ALIASES[intent.audience] != event.audience:
            raise RuntimeErrorCode("FOLLOW_RESOURCE_MISMATCH")
        claim = await db.execute(
            update(identity.FollowIntent)
            .where(
                identity.FollowIntent.call_id == turn.call_id,
                identity.FollowIntent.dispatch_id.is_(None),
            )
            .values(dispatch_id=event.id)
        )
        if claim.rowcount != 1:
            raise RuntimeErrorCode("FOLLOW_ALREADY_CLAIMED")
        page = intent.page_call
        await db.commit()
        return {"X-Workbench-Page-Call": page}


class Gateway:
    def __init__(self, path):
        self.path = path
        self.transport = McpHttpTransport()
        server = Server("dios-service-tools", version="1.0.0")
        self.manager = StreamableHTTPSessionManager(
            server,
            stateless=True,
            json_response=True,
            max_request_body_size=65536,
            security_settings=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=load(path).allowed_hosts,
                allowed_origins=[],
            ),
        )

        @server.list_tools()
        async def tools():
            token, turn = server.request_context.request.scope["service_turn"]
            return await self.list_tools(token, turn)

        # The SDK's process-wide tool cache cannot decide per-turn access.
        async def call(request):
            token, turn = server.request_context.request.scope["service_turn"]
            value = await self.dispatch(
                token, turn, request.params.name, request.params.arguments or {}
            )
            return types.ServerResult(value)

        server.request_handlers[types.CallToolRequest] = call

    async def __call__(self, scope, receive, send):
        try:
            (header,) = Request(scope).headers.getlist("authorization")
            scheme, token = header.split()
            if scheme.lower() != "bearer" or not token.isascii() or len(token) > 2048:
                raise ValueError
            scope["service_turn"] = token, await identity.resolve_grant(token)
        except (ValueError, HTTPException) as exc:
            status = (
                503
                if isinstance(exc, HTTPException) and exc.status_code == 503
                else 401
            )
            logging.getLogger(__name__).info(
                "Service tool ingress denied (HTTP %s)", status
            )
            return await JSONResponse(
                {"error": "SERVICE_GRANT_UNAVAILABLE"},
                status_code=status,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)

        async def no_store(message):
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *message.get("headers", []),
                    (b"cache-control", b"no-store"),
                ]
            await send(message)

        await self.manager.handle_request(scope, receive, no_store)

    async def list_tools(self, token, turn):
        event = ServiceToolEvent.start(turn, "tools/list", {})
        try:
            policy = load(self.path)
            grants = {}
            visible = []
            for name, resource in policy.resources.items():
                if resource.audience not in grants:
                    try:
                        grants[resource.audience] = await identity.resolve_grant(
                            token, resource.audience
                        )
                    except HTTPException as exc:
                        if exc.status_code != 403:
                            raise
                        grants[resource.audience] = None
                grant = grants[resource.audience]
                if not grant or grant.call_id != turn.call_id:
                    continue
                try:
                    target = await asyncio.to_thread(
                        authorize, policy, grant, name, token
                    )
                except (RuntimeErrorCode, ValueError, OSError):
                    continue
                visible.append(
                    types.Tool(
                        name=name,
                        description=resource.description,
                        inputSchema=target.registration["input_schema"],
                        annotations=types.ToolAnnotations(
                            readOnlyHint=target.read_only
                        ),
                    )
                )
            if turn != await identity.resolve_grant(token) or policy != load(self.path):
                raise RuntimeErrorCode("SERVICE_GRANT_CHANGED")
        except Exception:  # noqa: BLE001 - fail closed on discovery errors
            await event.record("discovery", "denied", "SERVICE_GRANT_UNAVAILABLE")
            return []
        await event.record(
            "discovery", "succeeded", "TOOLS_FILTERED", names=[t.name for t in visible]
        )
        return visible

    async def resolve(self, token, turn, name):
        policy = load(self.path)
        resource = policy.resources.get(name)
        if not resource:
            raise RuntimeErrorCode("MCP_TOOL_NOT_GRANTED")
        grant = await identity.resolve_grant(token, resource.audience)
        if grant.call_id != turn.call_id:
            raise RuntimeErrorCode("SERVICE_GRANT_CHANGED")
        return await asyncio.to_thread(authorize, policy, grant, name, token)

    async def dispatch(self, token, turn, name, args):
        # Never persist a caller-supplied name as a tool or target.
        event = ServiceToolEvent.start(turn, "unlisted", {})
        label = "unlisted"
        sent = False
        try:
            resource = load(self.path).resources.get(name)
            if not resource:
                raise RuntimeErrorCode("MCP_TOOL_NOT_GRANTED")
            label = name
            event = ServiceToolEvent.start(turn, name, args, resource.audience)
            target = await self.resolve(token, turn, name)
            if resource != target.resource:
                raise RuntimeErrorCode("SERVICE_GRANT_CHANGED")
            reg = target.registration
            if not Draft202012Validator(reg["input_schema"]).is_valid(args) or any(
                s.encode() in encoded(args) for s in (token, target.credential)
            ):
                raise RuntimeErrorCode("INVALID_ARGUMENTS")

            async def recheck():
                if target != await self.resolve(token, turn, name):
                    raise RuntimeErrorCode("SERVICE_GRANT_CHANGED")

            headers = {"Authorization": "Bearer " + target.credential}
            if not target.read_only:
                headers.update(await claim_page(turn, event))
                if "X-Workbench-Page-Call" in headers and target.gateway_secret_file:
                    headers["X-Workbench-Gateway-Secret"] = private_value(
                        target.gateway_secret_file
                    )
            async with self.transport.open(reg, headers) as channel:
                await recheck()
                # A crash after this commit may have reached the provider.
                await event.record(
                    "dispatch",
                    "result_unknown",
                    "DISPATCH_RESERVED",
                    claim=not target.read_only,
                    registration=reg["digest"],
                )
                sent = True
                await recheck()
                result = await monitored(
                    channel.call(reg["name"], args, event.id), recheck
                )
                proof = headers.get("X-Workbench-Gateway-Secret")
                if proof and proof.encode() in encoded(result):
                    raise RuntimeErrorCode("TOOL_RESULT_INVALID")
                response = verify_result(target, token, result)
                await recheck()
        except asyncio.CancelledError:
            with anyio.CancelScope(shield=True):
                await event.record(
                    "cancel", "result_unknown" if sent else "denied", "LOCAL_CANCELLED"
                )
            raise
        except Exception as exc:  # noqa: BLE001 - redact upstream errors
            code = "TOOL_RESULT_UNKNOWN" if sent else "MCP_TOOL_NOT_GRANTED"
            if isinstance(exc, HTTPException):
                cause = "GRANT_RECHECK_FAILED"
            elif isinstance(exc, RuntimeErrorCode):
                cause = exc.code
            else:
                cause = "SERVICE_TOOL_UNAVAILABLE"
            if isinstance(exc, RuntimeErrorCode) and exc.code in {
                "INVALID_ARGUMENTS",
                "WRITE_ALREADY_CLAIMED",
                "MCP_CONNECTION_REQUIRED",
                "MCP_CONNECTION_UNAVAILABLE",
                "FOLLOW_RESOURCE_MISMATCH",
                "FOLLOW_ALREADY_CLAIMED",
            }:
                code = exc.code
            if code == "WRITE_ALREADY_CLAIMED":
                event = ServiceToolEvent.start(turn, label, args, target.grant.audience)
            await event.record(
                "dispatch", "result_unknown" if sent else "denied", code, cause=cause
            )
            return failure(code)
        outcome = "failed" if response.isError else "succeeded"
        await event.record(
            "receipt", outcome, "TOOL_RECEIPT_VALIDATED", receipt=digest(result)
        )
        return response


async def monitored(coro, recheck):
    task = asyncio.create_task(coro)
    try:
        while not task.done():
            await asyncio.wait([task], timeout=0.5)
            if not task.done():
                await recheck()
        return task.result()
    finally:
        if not task.done():
            task.cancel()
        with anyio.CancelScope(shield=True):
            await asyncio.gather(task, return_exceptions=True)

"""Signed one-turn Service API. No access-token middleware or Worker identity is inherited."""

import asyncio
import hashlib
import secrets
import time

import anyio
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.db import database
from app.models.tables import Agent, ManagedServiceCall
from app.runtime.database import RuntimeErrorCode
from app.services import (
    agent_runtime,
    managed_admission,
    managed_runtime,
    service_profiles,
)
from app.services.http_internal import internal_client
from app.services.managed_service_recovery import CallOwner
from app.services.run_traces import service as traces
from app.services.service_runs import identity, protocol
from app.services.service_runs.identity import Nonce, Thread, Turn

router = APIRouter(prefix="/v1/agents/{agentId}/runs", tags=["service-runs"])


class OwnedResponse(StreamingResponse):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    await self.body_iterator.aclose()
                finally:
                    await self.owner.close("SERVICE_STREAM_INTERRUPTED")
                    await self.recorder.persist()


def nonce(claims, call_id):
    return Nonce(
        iss=claims.iss,
        jti=claims.jti,
        exp=claims.exp,
        call_id=call_id,
        action=claims.action,
        consumed_at=int(time.time()),
    )


async def admit(owner, app, claims, token):
    scope = settings.runtime_scope
    async with database.async_session() as db, managed_admission.gate(db):
        agent = await db.get(Agent, claims.agent_id)
        if (
            not agent
            or agent.mode != "service"
            or agent.mcp_server_ids
            or agent.mcp_config_path
        ):
            raise HTTPException(403, "SERVICE_NOT_ENABLED")
        profile = await asyncio.to_thread(
            service_profiles.checked_profile, agent, required=True
        )
        key = {
            "scope": scope,
            "app_id": claims.app_id,
            "agent_id": claims.agent_id,
            "thread_id": claims.thread_id,
        }
        thread = await db.get(Thread, key)
        if not thread:
            db.add(Thread(**key, iss=claims.iss, sub=claims.sub))
        elif (thread.iss, thread.sub) != (claims.iss, claims.sub):
            raise HTTPException(403, "THREAD_ACCESS_DENIED")
        turn = Turn(
            **key,
            iss=claims.iss,
            sub=claims.sub,
            run_id=claims.run_id,
            call_id=owner.id,
            token_hash=identity.digest(token),
            exp=claims.exp,
            policy_hash=identity.fingerprint(app, claims, profile),
            grants=app.agents[claims.agent_id][claims.sub],
        )
        if claims.follow:
            db.add(identity.FollowIntent(call_id=owner.id, **claims.follow.model_dump()))
        db.add_all([nonce(claims, owner.id), turn])
        # Same transaction as ManagedServiceCall and its native owner marker.
        await owner.begin(db, claims.agent_id)
        return turn


@router.post("", response_class=StreamingResponse)
async def run(agentId: str, request: Request):
    started, epoch = time.monotonic(), time.time()
    data = await protocol.body(request)
    config, app, claims = identity.authenticate(
        request, agentId, data["threadId"], data["runId"], "run"
    )
    protocol.check_image(data, settings.diagent_service_image)
    token = secrets.token_urlsafe(32)
    owner = CallOwner()
    try:
        turn = await admit(owner, app, claims, token)
    except IntegrityError:
        raise HTTPException(409, "DUPLICATE_SERVICE_REQUEST") from None
    except RuntimeErrorCode as exc:
        raise HTTPException(503, exc.code) from None
    deadline = min(
        started + config.total_seconds, time.monotonic() + claims.exp - time.time()
    )
    recorder = traces.Recorder(owner.id, started, epoch)
    response = OwnedResponse(
        stream(turn, token, data, deadline, config.idle_seconds, owner, recorder),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
            "X-Call-Id": owner.id,
        },
    )
    response.recorder = recorder
    response.owner = owner
    return response


@router.post("/{runId}/cancel")
async def cancel(agentId: str, runId: str, request: Request):
    data = await protocol.body(request, cancel=True)
    _, _, claims = identity.authenticate(
        request, agentId, data["threadId"], runId, "cancel"
    )
    try:
        async with asyncio.timeout(5), database.async_session() as db:
            await managed_admission.assert_not_restoring(db)
            turn = await db.scalar(
                select(Turn).where(
                    Turn.scope == settings.runtime_scope,
                    Turn.agent_id == agentId,
                    Turn.run_id == runId,
                    Turn.thread_id == claims.thread_id,
                    Turn.app_id == claims.app_id,
                    Turn.sub == claims.sub,
                    Turn.iss == claims.iss,
                )
            )
            if not turn:
                raise HTTPException(404, "RUN_NOT_FOUND")
            call = await db.get(ManagedServiceCall, turn.call_id)
            db.add(nonce(claims, turn.call_id))
            pending = call.state == "active"
            if pending:
                turn.stop_requested = True
            await db.commit()
            return JSONResponse(
                {
                    "requested": turn.stop_requested,
                    "state": call.state,
                    "outcome": turn.outcome or None,
                },
                status_code=202 if pending else 200,
            )
    except IntegrityError:
        raise HTTPException(409, "DUPLICATE_SERVICE_REQUEST") from None
    except (RuntimeErrorCode, TimeoutError):
        raise HTTPException(503, "SERVICE_STOP_UNCONFIRMED") from None


async def monitor(call_id, closing):
    while not closing.is_set():
        async with database.async_session() as db:
            turn = await db.get(Turn, call_id)
            if turn.stop_requested:
                return "SERVICE_STOP_REQUESTED"
            if not await asyncio.to_thread(identity.authorized, turn):
                return "SERVICE_ACCESS_REVOKED"
        try:
            await asyncio.wait_for(closing.wait(), timeout=0.2)
        except TimeoutError:
            continue


async def upstream(turn, token, data, idle, recorder):
    recorder.mark("waiting")
    # Serialize only readiness, never the lifetime of concurrent conversations.
    async with (
        database.async_session() as db,
        managed_runtime.serialized(
            "service-ready:" + managed_runtime.handle("service", turn.agent_id),
            timeout=60,
        ),
    ):
        recorder.mark("acquired")
        profile = await asyncio.to_thread(identity.profile_for, turn.agent_id)
        recorder.model = profile.config.model
        if not identity.authorized(turn, profile):
            raise HTTPException(403, "SERVICE_ACCESS_REVOKED")
        url = await agent_runtime.ensure_running(
            turn.agent_id, db, call_id=turn.call_id, service_digest=profile.digest
        )
        current = await identity.instance(turn.agent_id)
        active = await db.get(Turn, turn.call_id)
        if not await asyncio.to_thread(identity.authorized, active):
            raise HTTPException(403, "SERVICE_ACCESS_REVOKED")
        active.instance = current
        await db.commit()
    recorder.mark("ready")
    await managed_admission.dispatch(turn.call_id)
    recorder.mark("sent")
    headers = {
        "traceparent": recorder.traceparent,
        "Accept": "text/event-stream",
        "Authorization": "Bearer " + token,
    }
    async with (
        internal_client(timeout=idle) as client,
        client.stream("POST", url + "/v1/runs", json=data, headers=headers) as response,
    ):
        if (
            response.status_code != 200
            or response.headers.get("content-type", "").split(";")[0].strip()
            != "text/event-stream"
        ):
            raise ValueError
        async for event in protocol.events(response):
            yield event


async def settle(turn, terminal, receipt_hash):
    outcome = (
        "error"
        if terminal["type"] == "RUN_ERROR"
        else terminal.get("outcome", {}).get("type", "success")
    )
    async with database.async_session() as db:
        active = await db.get(Turn, turn.call_id)
        active.outcome = outcome
        active.receipt_hash = receipt_hash
        await managed_admission.finish_in_session(
            db,
            turn.call_id,
            complete=True,
            error="" if outcome == "success" else "SERVICE_" + outcome.upper(),
        )
        await db.commit()


async def stream(turn, token, data, deadline, idle, owner, recorder):
    receipt = hashlib.sha256()
    sequence = protocol.Sequence(turn)
    source = upstream(turn, token, data, idle, recorder)
    closing = asyncio.Event()
    watch = asyncio.create_task(monitor(turn.call_id, closing))
    frame = b""
    pending = None
    error = "SERVICE_STREAM_INVALID"
    try:
        while True:
            pending = asyncio.create_task(anext(source, None))
            done, _ = await asyncio.wait(
                [pending, watch],
                timeout=min(idle, max(0, deadline - time.monotonic())),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if watch in done:
                error = watch.result()
                break
            if not done:
                error = (
                    "SERVICE_DEADLINE"
                    if time.monotonic() >= deadline
                    else "SERVICE_IDLE_TIMEOUT"
                )
                break
            event = pending.result()
            if event is None:
                if sequence.terminal:
                    recorder.mark("stream_end")
                    await settle(turn, sequence.terminal, receipt.hexdigest())
                    yield frame
                    return
                error = "SERVICE_STREAM_INCOMPLETE"
                break
            frame = protocol.encode(event)
            if token.encode() in frame:
                raise ValueError
            sequence.accept(event)
            recorder.mark("event")
            if event["type"] == "TEXT_MESSAGE_CONTENT" and event["delta"]:
                recorder.mark("text")
            receipt.update(frame)
            if not sequence.terminal:
                yield frame
    except Exception:  # noqa: BLE001 - provider and parser errors may contain secrets
        error = "SERVICE_STREAM_INVALID"
    finally:
        with anyio.CancelScope(shield=True):
            recorder.mark("stream_end")
            tasks = [task for task in (watch, pending) if task]
            # Let the monitor release its SQLite read transaction normally.
            closing.set()
            if pending:
                pending.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await source.aclose()
    await owner.close(error)
    if not sequence.started:
        yield protocol.encode({"type": "RUN_STARTED", **sequence.ids})
    yield protocol.encode(
        {
            "type": "RUN_ERROR",
            "code": error,
            "message": "Service interrupted. Verify any tool effects.",
        }
    )


@router.post("/{runId}/trace")
async def own_trace(agentId: str, runId: str, request: Request):
    data = await protocol.body(request, cancel=True)
    _, app, claims = identity.authenticate(
        request, agentId, data["threadId"], runId, "trace"
    )
    try:
        async with asyncio.timeout(5), database.async_session() as db:
            await managed_admission.assert_not_restoring(db)
            row = (
                await db.execute(
                    traces.calls().where(
                        Turn.agent_id == agentId,
                        Turn.run_id == runId,
                        Turn.thread_id == claims.thread_id,
                        Turn.app_id == claims.app_id,
                        Turn.sub == claims.sub,
                        Turn.iss == claims.iss,
                    )
                )
            ).one_or_none()
            if not row:
                raise HTTPException(404, "RUN_NOT_FOUND")
            turn, call = row
            db.add(nonce(claims, turn.call_id))
            value = await traces.trace(db, turn, call)
            # Current authorization is required even for a cancelled or expired turn.
            _, current, fresh = identity.authenticate(
                request, agentId, turn.thread_id, runId, "trace"
            )
            if (
                app != current
                or claims != fresh
                or turn.policy_hash
                != await asyncio.to_thread(identity.fingerprint, current, turn)
            ):
                raise HTTPException(403, "SERVICE_ACCESS_REVOKED")
            await db.commit()
            return JSONResponse(value, headers={"Cache-Control": "no-store"})
    except IntegrityError:
        raise HTTPException(409, "DUPLICATE_SERVICE_REQUEST") from None
    except (RuntimeErrorCode, TimeoutError):
        raise HTTPException(503, "SERVICE_TRACE_UNAVAILABLE") from None

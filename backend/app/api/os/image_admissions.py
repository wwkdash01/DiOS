"""Operators select registered revisions. A separate runner claims and signs probes."""

from typing import Literal

from fastapi import Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.config import settings
from app.runtime.database import RuntimeErrorCode
from app.runtime.image_admission.manager import Admissions


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_version: int = Field(ge=0, le=2147483646)
    idempotency_key: str = Field(min_length=1, max_length=160)


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    signed: str = Field(min_length=1, max_length=65536)


def register(router, service):
    console_dependency = Depends(service)

    def manager(s=console_dependency):
        if s.principal is not None:
            raise RuntimeErrorCode("AUTH_OPERATOR_REQUIRED")
        return Admissions(s.db, s.scope)

    def runner(request: Request):
        console = getattr(request.app.state, "runtime_console", None)
        if not settings.runtime_console_enabled or not console:
            raise RuntimeErrorCode("AUTH_PROVIDER_UNAVAILABLE")
        m = Admissions(console.db, console.scope)
        headers = request.headers.getlist("authorization")
        if len(headers) != 1 or not headers[0].startswith("Bearer "):
            raise RuntimeErrorCode("AUTH_UNAUTHENTICATED")
        m.authenticate(headers[0][7:])
        return m

    operator_dependency = Depends(manager)
    runner_dependency = Depends(runner)

    @router.get("/image-admissions")
    async def listing(
        after: str = "", limit: int = Query(30, ge=1, le=50), m=operator_dependency
    ):
        return await m.listing(after, limit)

    @router.get("/approved-images")
    async def approved(
        after: str = "", limit: int = Query(30, ge=1, le=50), s=console_dependency
    ):
        return await Admissions(s.db, s.scope).listing(after, limit, s)

    @router.get("/image-admissions/{key}")
    async def show(
        key: str, version: int | None = Query(None, ge=1), m=operator_dependency
    ):
        return await m.show(key, version)

    @router.post("/image-admissions/runner/claim")
    async def claim(m=runner_dependency):
        return {"job": await m.claim()}

    @router.post("/image-admissions/runner/{key}/report")
    async def report(key: str, body: Submission, m=runner_dependency):
        result = await m.finish(key, body.signed)
        return {"version": result["version"], "state": result["state"]}

    @router.post("/image-admissions/{key}/{action}")
    async def command(
        key: str,
        action: Literal["start", "retry", "revoke"],
        body: Command,
        m=operator_dependency,
    ):
        return await m.command(key, action, **body.model_dump())

"""Use the runtime's normal service dependency for run and operator access."""

from fastapi import Depends, Query

from app.db import database
from app.models.tables import ManagedServiceCall
from app.runtime.database import RuntimeErrorCode
from app.services import managed_admission
from app.services.run_traces import service, task
from app.services.service_runs.identity import Turn


def register(router, dependency):
    bound = Depends(dependency)

    @router.get("/runs/{run_id}/trace")
    async def task_trace(run_id: str, console=bound):
        return await task.trace(console, run_id)

    def operator(console=bound):
        if console.principal is not None:
            raise RuntimeErrorCode("AUTH_OPERATOR_REQUIRED")

    admin = Depends(operator)

    @router.get("/service-traces")
    async def recent(limit: int = Query(20, ge=1, le=50), _=admin):
        async with database.async_session() as db:
            await managed_admission.assert_not_restoring(db)
            rows = await db.execute(
                service.calls()
                .order_by(ManagedServiceCall.created_at.desc(), Turn.call_id)
                .limit(limit)
            )
            return {
                "items": [
                    {
                        "call_id": turn.call_id,
                        "agent_id": turn.agent_id,
                        "run_id": turn.run_id,
                        "state": turn.outcome or call.state,
                        "started_at": service.epoch(call.created_at),
                    }
                    for turn, call in rows
                ]
            }

    @router.get("/service-traces/{call_id}")
    async def service_trace(call_id: str, _=admin):
        async with database.async_session() as db:
            await managed_admission.assert_not_restoring(db)
            row = (
                await db.execute(service.calls().where(Turn.call_id == call_id))
            ).one_or_none()
            if not row:
                raise RuntimeErrorCode("NOT_FOUND")
            return await service.trace(db, *row, operator=True)

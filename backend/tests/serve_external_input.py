"""Loopback-only synthetic execution with the public Runtime HTTP interfaces."""

import asyncio
import json
import os
import pathlib
import socket
import sys

import uvicorn
from app.runtime.schema import runs
from sqlalchemy import select
from test_runtime_external_input import ExternalInputTests


async def main(output):
    f = ExternalInputTests()
    await f.asyncSetUp()
    from app.api.os.application_contracts import router

    f.f.app.include_router(router, prefix="/api/os")
    created = False
    try:
        run = await f.execute(f.register)
        assert run["state"] == "waiting_input", run
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                f.f.app,
                host="127.0.0.1",
                port=port,
                log_level="warning",
                access_log=False,
            )
        )
        process = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            if process.done():
                raise RuntimeError("Server did not start")
            await asyncio.sleep(0.05)
        data = dict(
            base_url=f"http://127.0.0.1:{port}",
            run_id=f.run,
            token=f.f.tokens["a"],
            other_token=f.f.tokens["b"],
            question_id=f.q["id"],
            profile_id="review",
            sample_id="first-item",
            profile_digest=f.spec.fingerprint(),
        )
        with os.fdopen(
            os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w"
        ) as stream:
            created = True
            json.dump(data, stream)
        print("ready", flush=True)
        while not process.done():
            async with f.store.db.read(f.store.scope) as c:
                row = (
                    (
                        await c.execute(
                            select(runs)
                            .where(runs.c.state == "queued")
                            .order_by(runs.c.created_at, runs.c.id)
                            .limit(1)
                        )
                    )
                    .mappings()
                    .first()
                )
            if row:
                f.run = row["id"]
                f.path = "runs/" + f.run + "/question"
                if not row["attempt_id"]:
                    await f.execute(f.register)
                    continue

                async def finish():
                    ctx = await f.message("input.context")
                    assert ctx["results"][0]["id"] == "ask-1"

                state = await f.execute(finish, final=True)
                print(state["state"], flush=True)
            await asyncio.sleep(0.2)
        await process
    finally:
        if created:
            output.unlink(missing_ok=True)
        await f.f.asyncTearDown()


if __name__ == "__main__":
    asyncio.run(main(pathlib.Path(sys.argv[1])))

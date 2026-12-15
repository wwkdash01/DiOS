"""Fixed local workload. Report synthetic queueing, never prompts or credentials."""

import asyncio
import json
import time
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

KEY = Path("/run/secrets/model_key").read_text()
slots = asyncio.Semaphore(2)
active = 0


async def answer(request):
    global active
    if request.headers.get("authorization") != "Bearer " + KEY:
        return Response(status_code=403)
    data = await request.json()
    if data.get("model") != "demo":
        return Response(status_code=400)
    start = time.monotonic()
    await slots.acquire()
    waited = round(1000 * (time.monotonic() - start), 3)
    active += 1
    print(
        json.dumps(
            {"wait_ms": waited, "active": active, "stream": data.get("stream", False)}
        ),
        flush=True,
    )
    common = {"id": "probe", "created": 1, "model": "demo"}
    message = {"role": "assistant", "content": "accepted"}
    if not data.get("stream"):
        try:
            await asyncio.sleep(0.12)
            return JSONResponse(
                {
                    **common,
                    "object": "chat.completion",
                    "choices": [
                        {"index": 0, "message": message, "finish_reason": "stop"}
                    ],
                }
            )
        finally:
            active -= 1
            slots.release()

    async def chunks():
        global active
        try:
            for part in (message, {}):
                await asyncio.sleep(0.06)
                event = {
                    **common,
                    "object": "chat.completion.chunk",
                    "choices": [
                        {
                            "index": 0,
                            "delta": part,
                            "finish_reason": None if part else "stop",
                        }
                    ],
                }
                yield "data: " + json.dumps(event) + "\n\n"
            yield "data: [DONE]\n\n"
        finally:
            active -= 1
            slots.release()

    return StreamingResponse(chunks(), media_type="text/event-stream")


app = Starlette(routes=[Route("/v1/chat/completions", answer, methods=["POST"])])
uvicorn.run(app, host="0.0.0.0", port=8080, access_log=False, log_level="critical")

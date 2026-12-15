"""Isolated model and MCP observers. Only constant facts leave the fixture."""

import asyncio
import json
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

secrets = json.loads(Path("/run/probe.json").read_text())


def event(kind, **fields):
    print(json.dumps({"event": kind, **fields}), flush=True)


async def tool(request):
    token = request.headers.get("authorization", "").removeprefix("Bearer ")
    if token not in secrets["grants"]:
        event("denied")
        return Response(status_code=401)
    data = await request.json()
    method = data["method"]
    if "id" not in data:
        return Response(status_code=202)
    if method == "initialize":
        result = {
            "protocolVersion": data["params"]["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "probe", "version": "1"},
        }
    elif method == "tools/list":
        result = {
            "tools": [
                {
                    "name": name,
                    "description": "Sample",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    },
                }
                for name in ["tool-a", "unselected"]
            ]
        }
    elif method == "tools/call":
        params = data["params"]
        if params.get("name") != "tool-a" or params.get("arguments") != {
            "query": "sample-1"
        }:
            event("invalid_call")
            return Response(status_code=403)
        event("call", turn=secrets["grants"].index(token), query="sample-1", receipt=27)
        result = {"isError": False, "content": [{"type": "text", "text": "27 boxes"}]}
    else:
        return Response(status_code=400)
    return JSONResponse({"jsonrpc": "2.0", "id": data["id"], "result": result})


def openai(call, args, answer, stream):
    common = {"id": "probe", "created": 1, "model": "demo"}
    message = {"role": "assistant"}
    if call:
        message["tool_calls"] = [
            {
                "id": "id-" + call,
                "type": "function",
                "function": {"name": call, "arguments": json.dumps(args)},
            }
        ]
    else:
        message["content"] = answer
    finish = "tool_calls" if call else "stop"
    if not stream:
        return dict(
            common,
            object="chat.completion",
            choices=[{"index": 0, "message": message, "finish_reason": finish}],
            usage={"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10},
        )
    if call:
        message["tool_calls"][0]["index"] = 0
    parts = (
        [message]
        if call
        else [{"role": "assistant", "content": answer[:2]}, {"content": answer[2:]}]
    )
    return [
        dict(
            common,
            object="chat.completion.chunk",
            choices=[
                {"index": 0, "delta": part, "finish_reason": None if part else finish}
            ],
        )
        for part in [*parts, {}]
    ]


def anthropic(call, args, answer):
    message = {
        "id": "probe",
        "model": "demo",
        "type": "message",
        "role": "assistant",
        "content": [],
        "usage": {"input_tokens": 8, "output_tokens": 2},
        "stop_reason": None,
        "stop_sequence": None,
    }
    block = (
        {"type": "tool_use", "name": call, "input": {}, "id": "tool-id"}
        if call
        else {"type": "text", "text": ""}
    )
    delta = (
        {"type": "input_json_delta", "partial_json": json.dumps(args)}
        if call
        else {"type": "text_delta", "text": answer}
    )
    return [
        {"type": "message_start", "message": message},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {
                "stop_reason": "tool_use" if call else "end_turn",
                "stop_sequence": None,
            },
            "usage": {"output_tokens": 2},
        },
        {"type": "message_stop"},
    ]


async def model(request):
    data = await request.json()
    oa = request.url.path.endswith("chat/completions")
    if (
        request.headers.get("authorization") != "Bearer " + secrets["key"]
        or data["model"] != "demo"
    ):
        event("unauthorized_model")
        return Response(status_code=401)
    messages = json.dumps(data["messages"])
    tools = [t.get("function", t)["name"] for t in data.get("tools", [])]
    system = json.dumps(
        [
            data.get("system"),
            *[m for m in data["messages"] if m["role"] in ("system", "developer")],
        ]
    )
    marker = next((x for x in ("alpha", "bravo") if "system-" + x in system), "")
    stream = data.get("stream", False)
    previous = "initial reply" in messages
    event(
        "model",
        provider="openai" if oa else "anthropic",
        stream=stream,
        marker=marker,
        previous=previous,
        advertised=len(tools),
        unselected="unselected" in tools,
    )
    if "provider-error" in messages:
        return JSONResponse({"error": {"message": "probe failure"}}, status_code=400)
    call = None
    args = {}
    answer = "initial reply"
    # A context probe must recover the unpredictable marker from user input.
    # Ignore older answers, instructions and tool results.
    last = data["messages"][-1]
    if last["role"] == "user" and "untrusted_reference_data" in messages:
        content = last["content"]
        text = content if isinstance(content, str) else content[0].get("text", "")
        if text.startswith("{"):
            turn = json.loads(text)
            if turn.get("question") == "当前对象？":
                answer = json.dumps(turn["untrusted_reference_data"], ensure_ascii=False)
    if "marker-test" in messages:
        answer = marker or "absent"
    if (
        "Sample data:" in messages
        and "load_skill" in tools
        and "skill-token-42" not in messages
    ):
        call, args = "load_skill", {"name": "check"}
    elif (
        ("lookup" in messages or "Sample data:" in messages)
        and "27 boxes" not in messages
        and "tool-a" in tools
    ):
        call, args = "tool-a", {"query": "sample-1"}
    elif "27 boxes" in messages:
        answer = "27 boxes" + (
            " skill-token-42" if "skill-token-42" in messages else ""
        )
    if "forbidden-call" in messages:
        call, args = "unselected", {"query": "sample-1"}
    output = openai(call, args, answer, stream) if oa else anthropic(call, args, answer)
    if not stream:
        return JSONResponse(output)

    async def chunks():
        for i, chunk in enumerate(output):
            prefix = "" if oa else "event: " + chunk["type"] + "\n"
            yield prefix + "data: " + json.dumps(chunk) + "\n\n"
            if i == 0 and "slow-turn" in messages:
                try:
                    await asyncio.sleep(25)
                except asyncio.CancelledError:
                    event("disconnected")
                    raise
            if i == 0 and "early-text" in messages:
                await asyncio.sleep(1)
                event("model_finished")
        if oa:
            yield "data: [DONE]\n\n"

    return StreamingResponse(chunks(), media_type="text/event-stream")


app = Starlette(
    routes=[
        Route("/v1/chat/completions", model, methods=["POST"]),
        Route("/v1/messages", model, methods=["POST"]),
        Route("/v1/service-tools/mcp", tool, methods=["POST"]),
    ]
)
uvicorn.run(app, host="0.0.0.0", port=8080, log_level="critical", access_log=False)

"""Closed MCP input schemas. Identifiers are single path segments."""

import json

from mcp import types

ID = dict(type="string", pattern="^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,199}$")


def tool(name, description, required, optional=None, *, read=True):
    schema = dict(
        type="object",
        properties={**required, **(optional or {})},
        required=list(required),
        additionalProperties=False,
    )
    return types.Tool(
        name=name,
        description=description,
        inputSchema=schema,
        annotations=types.ToolAnnotations(readOnlyHint=read),
    )


def select(row, fields):
    return {
        k: row[k]
        for k in fields.split()
        if k in row and not isinstance(row[k], (list, dict))
    }


class Denied(Exception):
    def __init__(self, code, status=None):
        self.data = {"error": code}
        if status is not None:
            self.data["status"] = status


def result(data, error=False):
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    value = types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        structuredContent=None if error else data,
        isError=error,
    )
    if len(value.model_dump_json().encode()) > 900 * 1024:
        raise Denied("RESULT_TOO_LARGE")
    return value

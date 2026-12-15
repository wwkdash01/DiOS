"""Deterministic Chat Completions fixture. No external service or customer data."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path

KEY = Path("/run/secrets/model_key").read_text()


def answer(messages):
    prompt = next(m["content"] for m in messages if m["role"] == "user")
    if "Trial sample" in prompt:
        return dict(role="assistant", content="Trial succeeded.")
    replies = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
    if not replies:
        def call(identifier, name, **args):
            return dict(id=identifier, type="function", function=dict(name=name, arguments=json.dumps(args)))
        return dict(role="assistant", tool_calls=[
            call("quote-1", "tool-a", query="sample-1"),
            call("ask-1", "ask_user", question="How many units?"),
        ])
    if replies != {"quote-1": "A=12 B=10 C=11", "ask-1": "200"}:
        raise ValueError("Both original call IDs and verified results are required")
    return dict(role="assistant", content="B: 200 x 10 = 2000")


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer " + KEY:
            self.send_error(403)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        names = {t["function"]["name"] for t in body.get("tools", [])}
        if body["model"] != "demo" or body.get("stream") or not {"ask_user", "tool-a"} <= names:
            self.send_error(400)
            return
        message = answer(body["messages"])
        choice = dict(index=0, message=message, finish_reason="tool_calls" if "tool_calls" in message else "stop")
        data = json.dumps(dict(id="sample", object="chat.completion", created=1, model="demo", choices=[choice],
                               usage=dict(prompt_tokens=7, completion_tokens=3, total_tokens=10))).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()

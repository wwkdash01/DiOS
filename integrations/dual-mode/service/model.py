"""Offline OpenAI-compatible streaming probe. Trust only the mounted test credential."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        tools = [t["function"]["name"] for t in data.get("tools", [])]
        if (
            self.path != "/v1/chat/completions"
            or self.headers.get("Authorization")
            != "Bearer " + Path("/run/secrets/model_key").read_text()
            or data["model"] != "demo"
            or not data.get("stream")
            or tools != ["load_skill"]
        ):
            self.send_error(403)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, finish in [
            ({"role": "assistant", "content": "accepted"}, None),
            ({}, "stop"),
        ]:
            chunk = {
                "object": "chat.completion.chunk",
                "model": "demo",
                "created": 1,
                "id": "probe",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


ThreadingHTTPServer(("0.0.0.0", 8080), Model).serve_forever()

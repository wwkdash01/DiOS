"""Deterministic OpenAI-compatible endpoint for the internal qualification network."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path

KEY = Path("/run/secrets/model_key").read_text()


def answer(messages):
    prompt = next(m["content"] for m in messages if m["role"] == "user")
    if "Sample data:" not in prompt:
        raise ValueError("Expected a registered input")
    query = "source-1" if "Include source" in prompt else "sample-1"
    outputs = [m["content"] for m in messages if m["role"] == "tool"]
    if not outputs:
        name, args = "load_skill", {"name": "check"}
    elif len(outputs) == 1 and "Check the sample using tool-a" in str(outputs[0]):
        name, args = "tool-a", {"query": query}
    elif len(outputs) == 2 and query + ": OK" in str(outputs[1]):
        text = "Checked sample-1."
        if query == "source-1":
            text += " Source: source-1."
        return {"role": "assistant", "content": text}
    else:
        raise ValueError("Unexpected tool response")
    fn = {"name": name, "arguments": json.dumps(args)}
    return {"role": "assistant", "tool_calls": [{"id": "call-" + name, "type": "function", "function": fn}]}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer " + KEY:
            self.send_error(403)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        names = sorted(t["function"]["name"] for t in body.get("tools", []))
        if body["model"] != "demo" or body.get("stream") or names != ["load_skill", "tool-a"]:
            self.send_error(400)
            return
        message = answer(body["messages"])
        choice = dict(index=0, message=message, finish_reason="tool_calls" if "tool_calls" in message else "stop")
        data = json.dumps(dict(id="demo", object="chat.completion", created=1, model="demo", choices=[choice],
                               usage=dict(prompt_tokens=7, completion_tokens=3, total_tokens=10))).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()

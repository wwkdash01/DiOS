"""Offline consistency checks on the public projection of the native exercise."""

import hashlib
import json
from pathlib import Path
import sys


def check(ok, message):
    if not ok:
        raise ValueError(message)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def validate(report):
    first, second = report["manual"]["rounds"]
    denied, = report["deny"]["rounds"]
    rows = [report["trial"], first, second, denied]
    check(report["publication"] == "active" and report["principal"] == "subject:a", "Publication")
    check(report["manual"]["work_id"] != report["deny"]["work_id"], "Denial must use a separate work item")
    check([r["number"] for r in rows[1:]] == [1, 2, 1], "Round order")
    for name in ("manual", "deny"):
        check(report[name]["reader_dispatch_http"] == 403, "Read-only user was able to dispatch")
    for row, decision, state in ((first, "reject", "needs_revision"), (second, "accept", "confirmed")):
        event = row["decision"]
        check((event["actor"], event["mode"], event["decision"], row["work_state"]) ==
              (report["operator"], "manual", decision, state), "Wrong review decision")
    check(denied["decision"] is None and denied["work_state"] == "execution_failed", "Denied work accepted")
    for field in ("run", "attempt", "session", "authorization_digest"):
        check(len({r[field] for r in rows}) == 4, "Reused " + field)
    check(len({r["tool"]["id"] for r in rows}) == 4, "Reused invocation")
    check(len({r["receipt_digest"] for r in rows[:3]}) == 3, "Reused receipt")
    check(report["mcp_calls"] == [{"query": q} for q in ("sample-1", "sample-1", "source-1")], "MCP count or order")
    for row in rows:
        tool = row["tool"]
        check(row["process_id"] > 0 and row["self_approval_http"] in (403, 404), "Process or self-approval")
        if row is not report["trial"]:
            check(row["wrong_session_http"] == row["wrong_arguments_http"] == 409, "Changed approval accepted")
        check(tool["approver"] == "subject:c" and tool["tool_id"] == "tool-a", "Tool binding")
        query = "source-1" if row is second else "sample-1"
        check(tool["arguments"] == {"query": query} and sha(encoded(tool["arguments"])) == tool["arguments_digest"],
              "Tool arguments")
        frames = row["frames"]
        check(frames[0] == {"type": "session", "session_id": row["session"]}, "Session frame")
        stdout = b"".join(encoded(frame) + b"\n" for frame in frames)
        artifacts = row["artifacts"]
        logs, = [x for x in artifacts if x["kind"] == "stdout"]
        check(logs["digest"] == sha(stdout) and logs["size"] == len(stdout), "stdout mismatch")
        results = [x for x in artifacts if x["kind"] == "result"]
        if row is denied:
            check(row["state"] == "failed" and row["exit_code"] != 0 and not results and
                  tool["state"] == tool["approval_state"] == "denied" and not tool["receipt_available"] and
                  not tool["result_object_ref"] and "receipt_digest" not in row, "Denied call succeeded")
            check(frames[-1] == {"type": "error", "code": row["failure"]} and
                  not any(e["type"] == "result" for e in frames), "Unexpected denied terminal")
            continue
        check(row["state"] == tool["state"] == "succeeded" and row["exit_code"] == 0 and
              tool["approval_state"] == "consumed" and tool["receipt_available"], "Missing approval or completion")
        digests = {a["id"]: a["digest"] for a in artifacts}
        check(digests[tool["result_object_ref"]["id"]] == row["tool_output_digest"]
              and row["receipt_digest"] in digests.values(), "Missing tool artifacts")
        check([frame["type"] for frame in frames] == ["session", "output", "usage", "result"], "Frame order")
        check(frames[2]["session_id"] == frames[3]["session_id"] == row["session"], "Session changed")
        result, = results
        check(sha(encoded(row["result"])) == result["digest"] and row["result"] == frames[-1]["result"],
              "Result digest")
        expected = "Checked sample-1." + (" Source: source-1." if row is second else "")
        check(frames[1]["text"] == row["result"]["summary"] == expected, "Missing source correction")
        check(row["result"]["evidence"] == ["tool-a:sha256:" + sha((query + ": OK").encode())], "Tool evidence")


if __name__ == "__main__":
    data = json.loads(Path(sys.argv[1]).read_bytes())
    check(data["result"] == "PASS", "Incomplete run")
    validate(data)
    print("PASS")

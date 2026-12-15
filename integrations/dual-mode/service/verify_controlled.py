"""Offline consistency check of the synthetic two-provider capture."""

import json
from pathlib import Path


def check(ok, message):
    if not ok:
        raise ValueError(message)


def verify(data):
    tools = {
        "a1": "non1_list_catalog",
        "b1": "dios_list_resources",
        "a2": "dios_get_run",
        "b2": "dios_get_run",
        "a3": "non1_create_work",
        "b3": "non1_create_work",
        "a4": "non1_list_catalog",
    }
    pending = set(tools)
    check(len(data["records"]) == 14, "unexpected discovery or call count")
    for turn in data["events"]:
        label = turn["subject"] + str(turn["turn"])
        check(label in pending, "duplicate or unexpected turn")
        pending.remove(label)
        run = "turn-" + label
        frames = turn["frames"]
        failed = label in {"b2", "b3"}
        check(frames[0]["type"] == "RUN_STARTED", "missing start")
        check(frames[0]["threadId"] == label[0], "wrong thread")
        check(frames[0]["runId"] == run, "wrong run")
        stop = "RUN_ERROR" if failed else "RUN_FINISHED"
        check(frames[-1]["type"] == stop, "wrong terminal event")
        check(not any(f["type"].startswith("RUN_") for f in frames[1:-1]), "extra boundary")
        events = [f for f in frames if f["type"].startswith("TOOL_")]
        check([e["type"] for e in events] == [
            "TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT"
        ], "missing or repeated call")
        check(len({e["toolCallId"] for e in events}) == 1, "unpaired call")
        check(events[0]["toolCallName"] == tools[label], "wrong tool")
        records = [r for r in data["records"] if r["run"] == run]
        check(len(records) == 2 and len({r["call"] for r in records}) == 1, "wrong grant")
        discovery, action = records
        check(discovery["tool"] == "tools/list", "missing discovery")
        check(action["tool"] == tools[label], "wrong target")
        check(action["outcome"] == ("failed" if failed else "succeeded"), "wrong outcome")
        check(action["chain"][-1]["stage"] == "receipt", "missing receipt")
    check(not pending, "missing turn")
    model = data["model"]
    check(len(model) == 12 and sum(m["after_tool"] for m in model) == 5, "model requests")
    check(model[-2]["history"] == model[0]["history"] + 2, "history not supplied")


if __name__ == "__main__":
    verify(json.loads(Path(__file__).with_name("controlled-tools-20261215.json").read_text()))
    print("Verified 7 turns, 7 discoveries, 5 successful calls and 2 denials.")

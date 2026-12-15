"""Read-only, bounded timing projections. No event payloads or inferred model times."""

import math


def milliseconds(seconds):
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return None
    return round(seconds * 1000, 3)


class Timeline:
    def __init__(self, mode, run_id, state, start, duration, **links):
        self.spans = []
        self.missing = {
            k: "NOT_INSTRUMENTED" for k in ("model", "model_queue", "model_first_token")
        }
        self.data = {
            "mode": mode,
            "run_id": run_id,
            "state": state,
            "started_at": start,
            "duration_ms": duration,
            "call_id": None,
            "thread_id": None,
            "agent_id": None,
            "app_id": None,
            "trace_id": None,
            "instance": None,
            "model_id": None,
            "reason": None,
            "model_ms": None,
            "model_queue_ms": None,
            "model_first_token_ms": None,
            "truncated": False,
            "spans": self.spans,
            "missing": self.missing,
            **links,
        }
        self.add("run", 0, duration, "control", state, parent=None)

    def add(
        self,
        phase,
        start,
        duration,
        source,
        state="observed",
        *,
        parent="0",
        attempt=None,
        tool=None,
        invocation=None,
    ):
        if len(self.spans) >= 256:
            self.data["truncated"] = True
            return None
        sid = str(len(self.spans))
        self.spans.append(
            {
                "id": sid,
                "parent_id": parent,
                "phase": phase,
                "source": source,
                "start_ms": start,
                "duration_ms": duration,
                "state": state,
                "attempt_id": attempt["id"] if attempt else None,
                "session_id": attempt["session_id"] if attempt else None,
                "tool_id": tool,
                "invocation_id": invocation,
            }
        )
        return sid

    def interval(self, phase, start, end, source, state="observed", **links):
        offset = milliseconds(start - self.data["started_at"])
        duration = milliseconds(end - start) if end is not None else None
        if offset is None or end is not None and duration is None:
            self.missing[phase] = "CLOCK_ANOMALY"
        return self.add(phase, offset, duration, source, state, **links)

    def result(self):
        return {**self.data, "unknown": list(self.missing)}

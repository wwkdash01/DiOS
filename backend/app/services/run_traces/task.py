"""Use the same object, session, run and tool boundaries as TaskConsole.detail."""

from collections import defaultdict

from sqlalchemy import select

from app.runtime.tool_schema import evidence, invocations

from . import Timeline, milliseconds


async def tools(console, run_id, tree, parents):
    await console.authorize(run_id, "tool.read")
    async with console.db.read(console.scope) as c:
        rows = (
            (
                await c.execute(
                    select(
                        invocations.c.id,
                        invocations.c.tool_id,
                        invocations.c.attempt_id,
                        invocations.c.state,
                        invocations.c.created_at,
                        invocations.c.approval_state,
                    )
                    .where(
                        invocations.c.scope == console.scope,
                        invocations.c.run_id == run_id,
                        invocations.c.attempt_id.in_(parents),
                    )
                    .order_by(invocations.c.created_at.desc(), invocations.c.id)
                    .limit(51)
                )
            )
            .mappings()
            .all()
        )
        if not rows:
            return
        events = (
            (
                await c.execute(
                    select(
                        evidence.c.invocation_id,
                        evidence.c.stage,
                        evidence.c.decision["decision"].as_string().label("decision"),
                        evidence.c.created_at,
                    )
                    .where(
                        evidence.c.scope == console.scope,
                        evidence.c.invocation_id.in_([r["id"] for r in rows[:50]]),
                        evidence.c.stage.in_(
                            ("approval", "dispatch", "receipt", "result", "reconcile")
                        ),
                    )
                    .order_by(evidence.c.created_at, evidence.c.id)
                    .limit(251)
                )
            )
            .mappings()
            .all()
        )
    if len(rows) > 50 or len(events) > 250:
        tree.data["truncated"] = True
    timings = defaultdict(dict)
    for event in events[:250]:
        if event["stage"] == "dispatch" and event["decision"] != "allow":
            continue
        timings[event["invocation_id"]].setdefault(event["stage"], event["created_at"])
    for row in rows[:50]:
        parent, attempt = parents[row["attempt_id"]]
        links = {
            "parent": parent,
            "attempt": attempt,
            "tool": row["tool_id"],
            "invocation": row["id"],
        }
        stages = timings[row["id"]]
        if row["approval_state"] != "not_required":
            tree.interval(
                "tool_approval",
                row["created_at"],
                stages.get("approval"),
                "tool_ledger",
                row["approval_state"],
                **links,
            )
        if "dispatch" in stages:
            # An unknown outcome only bounds the local observation, never the provider's work.
            end = (
                stages.get("receipt") or stages.get("result") or stages.get("reconcile")
            )
            tree.interval(
                "mcp", stages["dispatch"], end, "tool_ledger", row["state"], **links
            )


async def trace(console, run_id):
    detail = await console.detail(run_id)
    diag = detail["diagnostics"]
    start = detail["created_at"]
    done = detail["state"] in ("succeeded", "failed", "cancelled")
    tree = Timeline(
        "task",
        run_id,
        detail["state"],
        start,
        milliseconds(detail["updated_at"] - start) if done else None,
        agent_id=detail["profile_id"],
        app_id=(detail.get("application") or {}).get("id"),
        truncated=diag["attempts_has_more"] or diag["governance_has_more"],
    )
    if detail["attempts"]:
        reason = (detail["attempts"][0]["error"] or {}).get("code")
        if reason in {
            "LEASE_EXPIRED",
            "PROCESS_EXITED",
            "PROCESS_DEADLINE_EXCEEDED",
            "RUN_BUDGET_EXHAUSTED",
            "RESULT_EXIT_CONFLICT",
            "OUTPUT_LIMIT_EXCEEDED",
            "RUNTIME_DISAPPEARED",
            "AUTH_REVOKED",
            "RUNTIME_EXIT_UNCONFIRMED",
            "WORK_AUTHORIZATION_UNAVAILABLE",
        }:
            tree.data["reason"] = reason
    parents = {}
    for attempt in reversed(detail["attempts"]):
        if attempt["epoch"] == 1:
            tree.interval("queue", start, attempt["started_at"], "runtime_ledger")
        parent = tree.interval(
            "attempt",
            attempt["started_at"],
            attempt["finished_at"],
            "runtime_ledger",
            attempt["state"],
            attempt=attempt,
        )
        parents[attempt["id"]] = (parent, attempt)
    if not parents and detail["state"] == "queued":
        tree.interval("queue", start, None, "runtime_ledger", "queued")
    for stage in diag["stages"]:
        parent, attempt = parents[stage["attempt_id"]]
        if stage["phase"] == "waiting_model":
            tree.missing["model"] = "PHASE_ONLY"
        tree.interval(
            stage["phase"],
            stage["started_at"],
            stage["ended_at"],
            "phase_report",
            "observed" if stage["ended_at"] is not None else "open",
            parent=parent,
            attempt=attempt,
        )
    if "tool.read" in detail["access"]:
        await tools(console, run_id, tree, parents)
    for event in diag["governance"]:
        timing = event["timing"] or {}
        if event["kind"] == "tool" and "tool.read" not in detail["access"]:
            continue
        for key, phase in (
            ("before_audit_seconds", "authorization"),
            ("opa_request_seconds", "opa"),
        ):
            if key in timing:
                parent, attempt = parents.get(event["attempt_id"], ("0", None))
                tree.add(
                    phase,
                    None,
                    milliseconds(timing[key]),
                    "monotonic",
                    event["outcome"],
                    parent=parent,
                    attempt=attempt,
                )
    await console.credential_recheck()
    await console.authorize(run_id, "run.read")
    if "tool.read" in detail["access"]:
        await console.authorize(run_id, "tool.read")
    return tree.result()

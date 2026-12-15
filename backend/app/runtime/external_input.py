"""Sequential external-input handoffs. The workload never supplies a tool result or a reply."""

import asyncio
from uuid import uuid4

from sqlalchemy import select

from .database import RuntimeErrorCode
from .execution_budgets import view
from .external_input_schema import questions, require
from .schema import artifacts, attempts, runs
from .store import digest, encoded, identifier
from .tool_schema import invocations
from .work_auth_schema import grants
from .work_authorizations import checked_work


def history_calls(params, prior=()):
    question, call_id, history = (params[k] for k in ("question", "call_id", "history"))
    error = RuntimeErrorCode("INVALID_INPUT_HISTORY")
    identifier(call_id)
    if not isinstance(question, str) or not question.strip() or len(question) > 4000:
        raise error
    if (
        not isinstance(history, list)
        or not 1 <= len(history) <= 128
        or len(encoded({k: params[k] for k in ("question", "call_id", "history")}))
        > 65536
    ):
        raise error
    calls = {}
    keys = set()
    for message in history:
        if (
            not isinstance(message, dict)
            or message.get("role") not in ("user", "assistant")
            or not isinstance(message.get("content"), str)
            or set(message) - {"role", "content", "tool_calls"}
        ):
            raise error
        if "tool_calls" not in message:
            continue
        batch = message["tool_calls"]
        if message["role"] != "assistant" or not isinstance(batch, list) or not batch:
            raise error
        for call in batch:
            if not isinstance(call, dict):
                raise error
            for k in ("id", "name"):
                identifier(call.get(k))
            if call["id"] in calls or not isinstance(call.get("arguments"), dict):
                raise error
            if call["id"] == call_id:
                if (
                    message is not history[-1]
                    or set(call) != {"id", "name", "arguments"}
                    or call["arguments"] != {"question": question}
                ):
                    raise error
            elif call["id"] in prior:
                if "key" in call:
                    raise error
            else:
                identifier(call.get("key"))
                if (
                    set(call) != {"id", "name", "arguments", "key"}
                    or call["key"] in keys
                ):
                    raise error
                keys.add(call["key"])
            calls[call["id"]] = call
    if call_id not in calls or len(calls) > 129:
        raise error
    return calls


async def load(c, run):
    row = (
        (
            await c.execute(
                select(questions)
                .where(
                    questions.c.scope == run["scope"], questions.c.run_id == run["id"]
                )
                .order_by(questions.c.sequence.desc())
                .limit(1)
            )
        )
        .mappings()
        .first()
    )
    if row and (
        digest(row["snapshot"]) != row["snapshot_digest"]
        or row["profile_digest"] != run["input"].get("profile_digest")
    ):
        raise RuntimeErrorCode("INPUT_HISTORY_CHANGED")
    return row


async def ledger(c, run, attempt_id):
    return (
        (
            await c.execute(
                select(invocations)
                .where(
                    invocations.c.scope == run["scope"],
                    invocations.c.run_id == run["id"],
                    invocations.c.attempt_id == attempt_id,
                )
                .limit(129)
            )
        )
        .mappings()
        .all()
    )


async def register(channel, params):
    store = channel.store
    async with store.db.transaction(store.scope) as c:
        await require(c)
        run, a, now = await store._owned(c, *channel.binding, authorize=True)
        previous = await load(c, run)
        links, prior = {}, {}
        if previous:
            if (
                channel.restored is None
                or not previous["reply"]
                or previous["attempt_id"] == a["id"]
            ):
                raise RuntimeErrorCode("INPUT_ALREADY_REQUESTED")
            snap = previous["snapshot"]
            if not isinstance(params["history"], list) or digest(
                params["history"][: len(snap["history"])]
            ) != digest(snap["history"]):
                raise RuntimeErrorCode("INPUT_HISTORY_CHANGED")
            links = dict(snap["links"])
            prior = {**snap["prior"], snap["call_id"]: previous["id"]}
        calls = history_calls(params, prior)
        if params["call_id"] in prior:
            raise RuntimeErrorCode("INVALID_INPUT_HISTORY")
        work = await checked_work(c, run, a, now, "execute")
        budget = await view(c, store.scope, run["id"], now)
        end = min(
            now + channel.policy["external_input"]["timeout_seconds"],
            work["expires_at"],
        )
        if budget:
            end = min(end, budget["deadline_at"])
        rows = {x["request_key"]: x for x in await ledger(c, run, a["id"])}
        for cid, call in calls.items():
            if cid in links or cid in prior:
                continue
            if cid == params["call_id"]:
                if call["name"] in channel.registered:
                    raise RuntimeErrorCode("INPUT_TOOL_CONFLICT")
                continue
            item = rows.pop("channel:" + digest(call["key"]), None)
            reg = channel.registered.get(call["name"])
            if (
                not item
                or not reg
                or item["registration_digest"] != reg["digest"]
                or item["tool_id"] != reg["id"]
                or item["binding"]["session_id"] != channel.session_id
                or digest(call["arguments"]) != item["arguments_digest"]
            ):
                raise RuntimeErrorCode("INPUT_TOOL_MISMATCH")
            if item["state"] not in {
                "succeeded",
                "failed",
                "dispatched",
                "result_unknown",
            }:
                raise RuntimeErrorCode("INPUT_TOOL_NOT_DISPATCHED")
            links[cid] = {
                k: item[k]
                for k in (
                    "id",
                    "tool_id",
                    "attempt_id",
                    "registration_digest",
                    "request_key",
                    "arguments_digest",
                )
            }
        if rows:
            raise RuntimeErrorCode("INPUT_TOOL_MISMATCH")
        snapshot = dict(params, links=links, prior=prior)
        qid = str(uuid4())
        await c.execute(
            questions.insert().values(
                id=qid,
                sequence=previous["sequence"] + 1 if previous else 1,
                scope=store.scope,
                run_id=run["id"],
                attempt_id=a["id"],
                session_id=a["session_id"],
                authorization_epoch=run["authorization_epoch"],
                profile_digest=run["input"]["profile_digest"],
                snapshot=snapshot,
                snapshot_digest=digest(snapshot),
                created_at=now,
                expires_at=end,
            )
        )
        await store._event(
            c,
            run,
            "input.registered",
            dict(attempt_id=a["id"], question_id=qid, history_digest=digest(snapshot)),
            now,
        )
    channel.question_id = qid
    return dict(id=qid, call_id=params["call_id"], state="registered", expires_at=end)


async def pause(channel, bridge):
    if (
        not bridge.session_id
        or bridge.session_id != channel.session_id
        or bridge.result is not None
        or bridge.seen[bridge.offset :].strip()
    ):
        raise RuntimeErrorCode("INPUT_EXIT_CONFLICT")
    store = channel.store
    async with store.db.transaction(store.scope) as c:
        run, a, now = await store._owned(c, *channel.binding, authorize=True)
        q = await load(c, run)
        if (
            not q
            or q["attempt_id"] != a["id"]
            or q["id"] != channel.question_id
            or q["session_id"] != a["session_id"]
            or a["state"] not in {"waiting_model", "streaming"}
            or now >= q["expires_at"]
        ):
            raise RuntimeErrorCode("INPUT_NO_LONGER_VALID")
        await c.execute(
            attempts.update()
            .where(attempts.c.id == a["id"])
            .values(state="completed", finished_at=now)
        )
        await close_grant(c, a)
        await store._event(
            c,
            run,
            "input.waiting",
            dict(question_id=q["id"], attempt_id=a["id"]),
            now,
            state="waiting_input",
        )


async def settled(c, run, q):
    linked = {x["id"] for x in q["snapshot"]["links"].values()}
    rows = {
        r["id"]: r
        for r in (
            await c.execute(
                select(invocations)
                .where(
                    invocations.c.scope == run["scope"],
                    invocations.c.run_id == run["id"],
                    (invocations.c.attempt_id == q["attempt_id"])
                    | invocations.c.id.in_(linked),
                )
                .limit(129)
            )
        ).mappings()
    }
    if len(rows) != len(q["snapshot"]["links"]):
        return None
    for link in q["snapshot"]["links"].values():
        r = rows.get(link["id"])
        if (
            not r
            or any(r[k] != v for k, v in link.items())
            or (
                r["attempt_id"] == q["attempt_id"]
                and r["binding"]["session_id"] != q["session_id"]
            )
            or r["state"] not in {"succeeded", "failed"}
            or not r["result_key"]
            or r["approval_state"] not in {"consumed", "not_required"}
        ):
            return None
    return rows


async def previous_answers(c, run, q):
    prior = q["snapshot"]["prior"]
    replies = dict(
        (
            await c.execute(
                select(questions.c.id, questions.c.reply).where(
                    questions.c.scope == run["scope"],
                    questions.c.run_id == run["id"],
                    questions.c.id.in_(list(prior.values())),
                )
            )
        ).all()
    )
    if len(replies) != len(prior) or not all(replies.values()):
        raise RuntimeErrorCode("INPUT_HISTORY_CHANGED")
    return {cid: replies[qid]["answer"] for cid, qid in prior.items()}


async def fits(c, run, q, rows):
    # Reserve envelope, invocation ids, Unicode JSON escaping, and history.
    size = (
        65536
        + len(encoded(q["snapshot"]["history"]))
        + len(encoded(await previous_answers(c, run, q)))
    )
    size += len(encoded(q["reply"]["answer"])) if q["reply"] else 24002
    keys = {r["result_key"] for r in rows.values()}
    sizes = dict(
        (
            await c.execute(
                select(artifacts.c.storage_key, artifacts.c.size).where(
                    artifacts.c.run_id == run["id"], artifacts.c.storage_key.in_(keys)
                )
            )
        ).all()
    )
    return (
        keys == sizes.keys()
        and size + sum(sizes[r["result_key"]] for r in rows.values()) < 2 * 1024 * 1024
    )


async def progress(c, store, run, q, now):
    if run["state"] != "waiting_input":
        return run
    if (
        not q
        or run["attempt_id"] != q["attempt_id"]
        or run["authorization_epoch"] != q["authorization_epoch"]
        or run["revoked"]
        or run["cancel_requested"]
        or now >= q["expires_at"]
    ):
        await store._event(c, run, "input.expired", {}, now, state="failed")
    else:
        rows = await settled(c, run, q)
        if rows is not None:
            if not await fits(c, run, q, rows):
                await store._event(
                    c,
                    run,
                    "input.context_too_large",
                    dict(code="TOOL_RESULT_TOO_LARGE"),
                    now,
                    state="failed",
                )
            elif q["reply"]:
                await store._event(
                    c,
                    run,
                    "input.ready",
                    dict(question_id=q["id"]),
                    now,
                    state="queued",
                )
    return await store._run(c, run["id"])


async def sweep(c, store, now):
    # No timers or locks held in the old Worker. No dependency on a polling client.
    query = select(runs).where(
        runs.c.scope == store.scope, runs.c.state == "waiting_input"
    )
    cursor = getattr(store, "_input_cursor", None)
    if cursor:
        query = query.where(runs.c.id > cursor)
    rows = (await c.execute(query.order_by(runs.c.id).limit(64))).mappings().all()
    store._input_cursor = rows[-1]["id"] if len(rows) == 64 else None
    for run in rows:
        try:
            q = await load(c, run)
        except RuntimeErrorCode as exc:
            await store._event(
                c, run, "input.invalid", dict(code=exc.code), now, state="failed"
            )
            continue
        if (
            not q
            or q["reply"]
            or q["expires_at"] <= now
            or run["revoked"]
            or run["cancel_requested"]
        ):
            await progress(c, store, run, q, now)


async def exchange(service, run_id, question_id=None, reply=None):
    store = service.store
    if not service.principal or not service.access_enforced:
        raise RuntimeErrorCode("AUTH_ACTION_DENIED")
    await service.authorize(run_id, "run.read")
    if reply:
        await service.authorize(run_id, "run.reply")
    if getattr(service, "credential_recheck", None):
        await service.credential_recheck()
    expired = False
    async with store.db.transaction(store.scope) as c:
        await require(c)
        run = await store._run(c, run_id)
        owner = run["input"].get("principal") or {}
        if any(
            owner.get(k) != service.principal[k]
            for k in ("issuer", "id", "scope", "subject", "actor")
        ):
            raise RuntimeErrorCode("NOT_FOUND")
        await asyncio.to_thread(service.check_access, run, "run.read")
        if reply:
            await asyncio.to_thread(service.check_access, run, "run.reply")
        now = await store.db.now(c)
        q = await load(c, run)
        run = await progress(c, store, run, q, now)
        if reply:
            original = (
                (
                    await c.execute(
                        select(questions).where(
                            questions.c.scope == store.scope,
                            questions.c.run_id == run_id,
                            questions.c.id == question_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if not original or reply["expected_version"] != 1:
                raise RuntimeErrorCode("VERSION_CONFLICT")
            if original["reply"]:
                if reply != original["reply"]:
                    raise RuntimeErrorCode("IDEMPOTENCY_CONFLICT")
            elif q["id"] != question_id or run["state"] != "waiting_input":
                expired = True
            else:
                used = await c.execute(
                    select(questions.c.id).where(
                        questions.c.scope == store.scope,
                        questions.c.run_id == run_id,
                        questions.c.reply_key == reply["idempotency_key"],
                    )
                )
                if used.first():
                    raise RuntimeErrorCode("IDEMPOTENCY_CONFLICT")
                await checked_work(c, run, q, now, "execute")
                now = await store.db.now(c)
                if now >= q["expires_at"]:
                    await progress(c, store, run, q, now)
                    expired = True
                else:
                    await c.execute(
                        questions.update()
                        .where(questions.c.id == q["id"])
                        .values(
                            reply=reply,
                            replied_at=now,
                            reply_key=reply["idempotency_key"],
                        )
                    )
                    await store._event(
                        c,
                        run,
                        "input.replied",
                        dict(
                            question_id=q["id"],
                            operator_digest=digest(reply["operator"]),
                        ),
                        now,
                    )
                    q = await load(c, run)
                    run = await progress(c, store, await store._run(c, run_id), q, now)
        result = dict(
            run_id=run_id, state=run["state"], version=run["version"], question=None
        )
        if run["state"] == "waiting_input" and not q["reply"]:
            await checked_work(c, run, q, now, "execute")
            result["question"] = dict(
                id=q["id"],
                call_id=q["snapshot"]["call_id"],
                text=q["snapshot"]["question"],
                expires_at=q["expires_at"],
                version=1,
            )
        if reply:
            result["receipt"] = dict(
                question_id=question_id,
                operator=reply["operator"],
                idempotency_key=reply["idempotency_key"],
            )
    if expired:
        raise RuntimeErrorCode("INPUT_NO_LONGER_VALID")
    return result


async def context(channel):
    store = channel.store
    async with store.db.read(store.scope) as c:
        await require(c)
        run, a, now = await store._owned(c, *channel.binding, authorize=True)
        q = await load(c, run)
        if not q:
            return None
        if (
            q["attempt_id"] == a["id"]
            or not q["reply"]
            or q["authorization_epoch"] != run["authorization_epoch"]
        ):
            raise RuntimeErrorCode("INPUT_NO_LONGER_VALID")
        rows = await settled(c, run, q)
        if rows is None:
            raise RuntimeErrorCode("TOOL_RECONCILIATION_REQUIRED")
        answers = await previous_answers(c, run, q)
    snap = q["snapshot"]
    results = []
    for cid, call in history_calls(snap, answers).items():
        if cid in answers:
            results.append(dict(id=cid, answer=answers[cid]))
            continue
        if cid == snap["call_id"]:
            results.append(dict(id=cid, answer=q["reply"]["answer"]))
            continue
        item = rows[snap["links"][cid]["id"]]
        reg = channel.registered.get(call["name"])
        if (
            not reg
            or reg["id"] != item["tool_id"]
            or reg["digest"] != item["registration_digest"]
        ):
            raise RuntimeErrorCode("TOOL_REGISTRATION_CHANGED")
        current = await asyncio.to_thread(channel.gate.catalog.registration, reg["id"])
        if current["digest"] != reg["digest"]:
            raise RuntimeErrorCode("TOOL_REGISTRATION_CHANGED")
        async with store.db.read(store.scope) as c:
            from .delegations import check_work

            work = await checked_work(c, run, a, await store.db.now(c), "execute")
            await check_work(c, store.db, run, work, reg["permission"])
        result = await channel.read_result(item)
        results.append(dict(id=cid, invocation_id=item["id"], result=result))
    await channel._owner()
    if channel.restored is None:
        async with store.db.transaction(store.scope) as c:
            run, a, now = await store._owned(c, *channel.binding, authorize=True)
            await store._event(
                c,
                run,
                "input.restored",
                dict(attempt_id=a["id"], question_id=q["id"]),
                now,
            )
    channel.restored = rows
    return dict(
        version=1,
        run_id=run["id"],
        question_id=q["id"],
        call_id=snap["call_id"],
        history=snap["history"],
        results=results,
    )


async def guard(channel, c, run, key, reg, arguments):
    if channel.question_id:
        raise RuntimeErrorCode("INPUT_ALREADY_REQUESTED")
    if channel.restored is None and await load(c, run):
        raise RuntimeErrorCode("INPUT_CONTEXT_REQUIRED")
    old = (
        await c.execute(
            select(invocations.c.id)
            .where(
                invocations.c.scope == run["scope"],
                invocations.c.run_id == run["id"],
                invocations.c.attempt_id != run["attempt_id"],
                (invocations.c.request_key == key)
                | (
                    (invocations.c.tool_id == reg["id"])
                    & (invocations.c.arguments_digest == digest(arguments))
                ),
            )
            .limit(1)
        )
    ).first()
    if old:
        raise RuntimeErrorCode("INPUT_TOOL_REPLAY_DENIED")


async def reconcile(c, run, a, receipt, provider, state, failure, now):
    """Recover the gap between a confirmed exit receipt and committing the wait."""
    from .bridge import JsonlBridge
    from .external_input_schema import check
    from .schema import events

    if not await check(c):
        return state, failure
    q = await load(c, run)
    if not q:
        return state, failure
    if q["attempt_id"] != a["id"]:
        if state == "succeeded":
            linked = (
                await c.execute(
                    select(events.c.id)
                    .where(
                        events.c.run_id == run["id"],
                        events.c.type == "input.restored",
                        events.c.payload["detail"]["attempt_id"].as_string() == a["id"],
                    )
                    .limit(1)
                )
            ).first()
            if not linked:
                return "failed", "INPUT_CONTEXT_REQUIRED"
        return state, failure
    if state == "succeeded":
        return "failed", "INPUT_EXIT_CONFLICT"
    if (
        failure not in {"RESULT_INCOMPLETE", "CONTROL_PLANE_UNAVAILABLE"}
        or receipt["truncated"]
        or receipt["observation"]["exit_code"] != 0
        or q["expires_at"] <= now
        or a["session_id"] != q["session_id"]
    ):
        return state, failure
    bridge = JsonlBridge()
    try:
        bridge.feed(
            await asyncio.to_thread(lambda: b"".join(provider.read(receipt["stdout"])))
        )
        if (
            bridge.seen[bridge.offset :].strip()
            or bridge.result is not None
            or bridge.session_id != a["session_id"]
        ):
            return state, failure
        await checked_work(c, run, a, now, "execute")
    except RuntimeErrorCode as exc:
        return "failed", exc.code
    await close_grant(c, a)
    return "waiting_input", None


async def close_grant(c, a):
    await c.execute(
        grants.update()
        .where(grants.c.attempt_id == a["id"])
        .values(state="closed", version=grants.c.version + 1)
    )

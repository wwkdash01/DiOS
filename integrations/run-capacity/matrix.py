"""Small, fixed, local-only load matrix. There is no external target option."""

import argparse
import asyncio
import json
import math
import secrets
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "run-traces"))
from app.runtime.adapter import LaunchSpec, Mount
from app.runtime.bridge import JsonlBridge
from lab import AGENTS, environment, ms

# scenario, scheduled turns, closed clients, applications, agents, open requests/sec
CASES = [
    ("single", 8, 1, 1, 1, None),
    ("four", 12, 4, 1, 1, None),
    ("twelve", 24, 12, 1, 1, None),
    ("two_apps", 24, 12, 2, 1, None),
    ("two_agents", 24, 12, 1, 2, None),
    ("mixed", 48, 4, 1, 1, None),
    ("open_low", 8, 0, 1, 1, 4),
    ("open_high", 36, 0, 1, 1, 18),
]


def p95(values):
    values = sorted(x for x in values if x is not None)
    return values[math.ceil(0.95 * len(values)) - 1] if values else None


async def task(env):
    handle = "matrix-" + secrets.token_hex(8)
    spec = LaunchSpec(
        env.image,
        ("python", "-m", "dual_agent", "task"),
        environment={
            "HOME": "/tmp",
            "DIOS_RUN_ID": handle,
            "DIOS_ATTEMPT_ID": handle,
            "DIOS_WORK_INPUT": json.dumps({"prompt": "Test the sample."}),
        },
        network=env.network,
        user="10001:10001",
        working_dir="/app",
        memory_bytes=1024**3,
        mounts=(
            Mount(str(env.key), "/run/secrets/model_key"),
            Mount(str(env.root / "agent.json"), "/opt/dios/agent.json"),
            Mount(str(env.root / "SKILL.md"), "/opt/dios/skills/check/SKILL.md"),
        ),
    )
    adapter = env.adapter
    start = time.monotonic()
    try:
        async with asyncio.timeout(45):
            current = await adapter.start(handle, spec)
            while current.alive:
                await asyncio.sleep(0.1)
                current = await adapter.observe(handle)
            logs = await adapter.logs(handle, 262144)
            bridge = JsonlBridge()
            bridge.feed(logs.stdout, final=True)
            return {
                "succeeded": current.exit_code == 0
                and not logs.truncated
                and bridge.valid_result(bridge.result),
                "total_ms": ms(start),
                "exit": current.exit_code,
            }
    finally:
        current = await adapter.observe(handle)
        if current.alive:
            await adapter.stop(handle)
        if current.state != "absent":
            await adapter.remove(handle)


async def observe(containers):
    def sample(container):
        stats = container.stats(stream=False, one_shot=True)
        return (
            stats.get("cpu_stats", {}).get("cpu_usage", {}).get("total_usage"),
            stats.get("memory_stats", {}).get("usage"),
        )

    return await asyncio.gather(*(asyncio.to_thread(sample, c) for c in containers))


def resource(first, last):
    cpu = None
    if first[0] is not None and last[0] is not None and last[0] >= first[0]:
        cpu = round((last[0] - first[0]) / 1e9, 4)
    return {"cpu_seconds": cpu, "memory_end_bytes": last[1]}


async def case(env, name, count, clients, apps, agents, rate):
    containers = []
    for i in range(agents):
        current = await env.adapter.observe(env.handles[i])
        containers.append(
            env.adapter.client.containers.get(current.process_instance.split(":")[0])
        )
    containers.append(env.model)
    beginning = await observe(containers)
    index = len(env.logs())
    active = peak = 0
    errors = Counter()
    rows = []
    lag = []
    start = time.monotonic()

    async def one(i, user):
        nonlocal active, peak
        if rate:
            due = start + i / rate
            await asyncio.sleep(max(0, due - time.monotonic()))
            lag.append(ms(due))
        active += 1
        peak = max(peak, active)
        try:
            row = await env.turn(
                f"{name}-{i}",
                ("app-a", "app-b")[user % apps],
                AGENTS[user % agents],
                "u" + str(user),
            )
            rows.append(row)
            if not row["success"]:
                errors["terminal"] = errors["terminal"] + 1
        except httpx.HTTPStatusError as exc:
            errors[str(exc.response.status_code)] += 1
        except httpx.HTTPError:
            errors["transport"] += 1
        finally:
            active -= 1

    async def closed(user):
        for i in range(user, count, clients):
            await one(i, user)

    background = asyncio.create_task(task(env)) if name == "mixed" else None
    try:
        if rate:
            await asyncio.gather(*(one(i, i % 12) for i in range(count)))
        else:
            await asyncio.gather(*(closed(i) for i in range(clients)))
        seconds = time.monotonic() - start
    finally:
        task_result = await background if background else None
    ending = await observe(containers)
    model = env.logs()[index:]
    if task_result:
        task_result["within_window"] = task_result["total_ms"] <= seconds * 1000
        task_result["nonstream_calls"] = sum(not row["stream"] for row in model)
    stages = []
    for row in rows:
        try:
            trace = await env.trace(row)
            stages.append({s["phase"]: s["duration_ms"] for s in trace["spans"]})
        except (TimeoutError, httpx.HTTPError):
            continue
    return {
        "scenario": name,
        "requests": count,
        "clients": clients or None,
        "apps": apps,
        "agents": agents,
        "offered_rps": rate,
        "elapsed_seconds": round(seconds, 3),
        "completed_per_second": round(len(rows) / seconds, 3),
        "peak_inflight": peak,
        "errors": dict(errors),
        "rejection_rate": round(
            sum(v for k, v in errors.items() if k.startswith("4")) / count, 4
        ),
        "error_rate": round(sum(errors.values()) / count, 4),
        "observed_traces": len(stages),
        "model_requests": len(model),
        "model_max_active": max((x["active"] for x in model), default=0),
        "p95_ms": {
            "arrival_lag": p95(lag),
            "model_fixture_queue": p95(x["wait_ms"] for x in model),
            "client_first_text": p95(x["first_ms"] for x in rows),
            "client_total": p95(x["total_ms"] for x in rows),
            **{
                k: p95(x.get(k) for x in stages)
                for k in [
                    "gateway",
                    "instance_wait",
                    "instance_ready",
                    "first_text",
                    "mcp",
                ]
            },
        },
        "resources": {
            **{
                "service_" + str(i + 1): resource(beginning[i], ending[i])
                for i in range(agents)
            },
            "model": resource(beginning[-1], ending[-1]),
        },
        "task": task_result,
    }


async def main(args):
    async with environment(args.image, args.fixture_image, args.desktop_relay) as env:
        host = env.adapter.client.info()
        for i, agent in enumerate(AGENTS):
            row = await env.turn("ready-" + str(i), agent=agent)
            if not row["success"]:
                raise ValueError("warmup failed")
            await env.trace(row)
        data = {
            "image": env.image,
            "fixture_image": env.fixture,
            "desktop_relay": args.desktop_relay,
            "platform": env.platform,
            "docker_cpus": host.get("NCPU"),
            "docker_memory_bytes": host.get("MemTotal"),
            "model": {
                "replicas": 1,
                "slots": 2,
                "delay_ms": 120,
                "stream_first_ms": 60,
            },
            "unknown": [
                "real_model_queue",
                "model_token_rate",
                "remaining_capacity",
                "production_slo",
            ],
            "cases": [],
            "started_at": time.time(),
        }
        for params in CASES:
            result = await case(env, *params)
            print(
                params[0],
                result["errors"],
                result["observed_traces"],
                result["task"],
                flush=True,
            )
            data["cases"].append(result)
        data["finished_at"] = time.time()
        data["complete"] = all(
            not r["errors"]
            and r["observed_traces"] == r["requests"]
            and r["model_requests"] == r["requests"] + int(r["scenario"] == "mixed")
            and 0 < r["model_max_active"] <= 2
            and all(
                r["p95_ms"][key] is not None
                for key in (
                    "client_total",
                    "client_first_text",
                    "model_fixture_queue",
                    "gateway",
                    "instance_wait",
                )
            )
            and (
                r["scenario"] != "mixed"
                or (
                    r["task"]["succeeded"]
                    and r["task"]["within_window"]
                    and r["task"]["nonstream_calls"] == 1
                )
            )
            for r in data["cases"]
        )
        with args.output.open("x") as stream:
            stream.write(json.dumps(data, indent=2) + "\n")
        if not data["complete"]:
            raise ValueError(
                "Incomplete matrix. Inspect the output before interpreting."
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--fixture-image", required=True)
    parser.add_argument("--desktop-relay", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(main(parser.parse_args()))

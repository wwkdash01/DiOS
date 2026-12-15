"""Black-box launch and observation on a dedicated runner. Never import from HTTP."""

import asyncio
import json
import secrets
import sys
import tempfile
import time
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import tasks
from app.runtime.adapter import LaunchSpec, Mount
from app.runtime.bridge import JsonlBridge
from app.runtime.docker_adapter import DockerRuntimeAdapter
from app.runtime.image_admission.contract import CHECKS, Observation, Report
from app.services.service_runs import protocol

HERE = Path(__file__).resolve().parent


def file(root, name, data):
    target = root / name
    target.write_text(data)
    target.chmod(0o444)
    return target


class Probe:
    def __init__(self, job, root):
        self.job, self.root = job, root
        self.network = "probe-" + secrets.token_hex(8)
        self.adapter = DockerRuntimeAdapter(self.network)
        self.observations = {
            k: Observation(facts={}, reason="ENVIRONMENT_UNAVAILABLE") for k in CHECKS
        }
        self.key = secrets.token_urlsafe(32)
        self.grants = [secrets.token_urlsafe(32) for _ in range(24)]
        self.serial = 0

    def observe(self, case, **facts):
        self.observations[case] = Observation(facts=facts)

    def setup(self, stack, desktop):
        client = self.adapter.client
        stack.callback(client.close)
        if client.api.base_url != "http+docker://localhost":
            raise ValueError("local daemon required")
        image = client.images.get(self.job.image)
        trusted = client.images.get(self.job.fixture_image)
        if (
            image.id != self.job.image
            or trusted.id != self.job.fixture_image
            or image.id == trusted.id
        ):
            raise ValueError("independent fixed fixture required")
        self.platform = image.attrs["Os"] + "/" + image.attrs["Architecture"]
        bridge = client.networks.create(self.network, internal=True)
        stack.callback(bridge.remove)
        self.key_path = file(self.root, "key", self.key)
        auth = file(
            self.root,
            "probe.json",
            json.dumps({"key": self.key, "grants": self.grants}),
        )
        self.fixture = client.containers.run(
            trusted.id,
            ["python", "-c", (HERE / "fixture.py").read_text()],
            name=self.network,
            user="10001:10001",
            network=self.network,
            read_only=True,
            cap_drop=["ALL"],
            use_config_proxy=False,
            security_opt=["no-new-privileges:true"],
            detach=True,
            volumes={str(auth): {"mode": "ro", "bind": "/run/probe.json"}},
        )
        stack.callback(self.fixture.remove, force=True)
        if desktop:
            sys.path.insert(0, str(HERE.parent / "dual-mode/service"))
            from check import desktop_relay

            desktop_relay(stack, self.adapter, trusted.id, self.network)

    def logs(self):
        raw = self.fixture.logs(stdout=True, stderr=False, tail=500)
        return [json.loads(line) for line in raw.splitlines()]

    def config(self, root, provider, marker, tools, service):
        endpoint = f"http://{self.network}:8080"
        data = {
            "provider": provider,
            "model": "demo",
            "base_url": endpoint + "/v1" if provider == "openai" else endpoint,
            "skills": ["check"] if marker else [],
            "tools": ["tool-a"] if tools else [],
        }
        if tools and service:
            data["tool_gateway"] = endpoint + "/v1/service-tools/mcp"
        mounts = [Mount(str(self.key_path), "/run/secrets/model_key")]
        if marker:
            skill = file(
                root,
                "SKILL.md",
                f"---\nname: check\ndescription: system-{marker}\n---\nskill-token-42\n",
            )
            mounts.append(Mount(str(skill), "/opt/dios/skills/check/SKILL.md"))
        config = file(root, "agent.json", json.dumps(data))
        mounts.append(Mount(str(config), "/opt/dios/agent.json"))
        return tuple(mounts)

    @asynccontextmanager
    async def launch(
        self, mode, provider="openai", marker="", tools=False, payload=None
    ):
        handle = "probe-" + secrets.token_hex(10)
        root = self.root / handle
        root.mkdir()
        mounts = self.config(root, provider, marker, tools, mode == "service")
        env = {"HOME": "/tmp"}
        if mode == "task":
            env.update(
                DIOS_RUN_ID=handle,
                DIOS_ATTEMPT_ID=handle,
                DIOS_WORK_INPUT=json.dumps(payload),
            )
        spec = LaunchSpec(
            self.job.image,
            ("python", "-m", "dual_agent", mode),
            kind=mode,
            user="10001:10001",
            mounts=mounts,
            environment=env,
            network=self.network,
            working_dir="/app",
            memory_bytes=1024**3,
        )
        try:
            observed = await self.adapter.start(handle, spec)
            native = self.adapter.client.containers.get(
                observed.process_instance.split(":")[0]
            )
            if native.attrs["Image"] != self.job.image:
                raise ValueError("wrong image")
            if mode == "service":
                endpoint = await self.adapter.endpoint(handle, 8000)
                async with httpx.AsyncClient(
                    base_url=endpoint, trust_env=False, timeout=18
                ) as client:
                    for _ in range(60):
                        try:
                            if (
                                await client.get("/health", timeout=1)
                            ).status_code == 200:
                                break
                        except httpx.HTTPError:
                            pass
                        await asyncio.sleep(0.25)
                    else:
                        raise TimeoutError
                    yield client, observed.process_instance
            else:
                async with asyncio.timeout(45):
                    while observed.alive:
                        await asyncio.sleep(0.2)
                        observed = await self.adapter.observe(handle)
                logs = await self.adapter.logs(handle, 262144)
                if logs.truncated:
                    raise ValueError("truncated output")
                yield observed.exit_code, logs.stdout
        finally:
            current = await self.adapter.observe(handle)
            if current.alive:
                await self.adapter.stop(handle, grace_seconds=2)
            if current.state != "absent":
                await self.adapter.remove(handle)

    def request(self, prompt, history=()):
        self.serial += 1
        ids = {"threadId": "thread", "runId": "turn-" + str(self.serial)}
        data = {
            **ids,
            "protocolVersion": "1.0",
            "messages": [
                *history,
                {"role": "user", "id": "u" + str(self.serial), "content": prompt},
            ],
        }
        return {
            "json": data,
            "headers": {
                "Authorization": "Bearer " + self.grants[self.serial],
                "Accept": "text/event-stream",
            },
        }

    async def turn(self, client, prompt, history=(), *, context=None):
        req = self.request(prompt, history)
        data = req["json"]
        if context is not None:
            data["context"] = context
        seq = protocol.Sequence(
            SimpleNamespace(thread_id=data["threadId"], run_id=data["runId"])
        )
        events = []
        early = False
        async with client.stream("POST", "/v1/runs", **req) as response:
            response.raise_for_status()
            if not response.headers.get("content-type", "").startswith(
                "text/event-stream"
            ):
                raise ValueError
            async for event in protocol.events(response):
                seq.accept(event)
                events.append(event)
                if len(events) > 256:
                    raise ValueError
                if event["type"] == "TEXT_MESSAGE_CONTENT" and "early-text" in prompt:
                    early |= not any(
                        r["event"] == "model_finished" for r in self.logs()
                    )
        return SimpleNamespace(
            events=events,
            kinds=[e["type"] for e in events],
            early=early,
            finished=bool(
                seq.terminal
                and seq.terminal["type"] == "RUN_FINISHED"
                and seq.terminal.get("outcome", {}).get("type", "success") == "success"
            ),
            text="".join(
                e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT"
            ),
            messages=data["messages"],
        )

    async def first(self):
        async with self.launch("service", marker="alpha", tools=True) as (
            client,
            instance,
        ):
            self.observe("S01", port=8000, http=200)
            result = await self.turn(client, "early-text")
            logs = self.logs()
            self.observe(
                "S02",
                early_delta=result.early
                and any(r["event"] == "model_finished" for r in logs),
                finished=result.finished,
                calls=sum(r["event"] == "call" for r in logs),
            )
            msg = next(
                e["messageId"]
                for e in result.events
                if e["type"] == "TEXT_MESSAGE_START"
            )
            self.history = [
                *result.messages,
                {"id": msg, "role": "assistant", "content": result.text},
            ]
            self.first_id = instance
            self.markers = int((await self.turn(client, "marker-test")).text == "alpha")
            count = len(self.logs())
            request = self.request("invalid")
            request["json"]["forwardedProps"] = {"model": "invalid"}
            bad = await client.post("/v1/runs", **request)
            self.observe(
                "S05",
                client_error=400 <= bad.status_code < 500,
                model_calls=sum(r["event"] == "model" for r in self.logs()[count:]),
            )
            error = await self.turn(client, "provider-error")
            self.observe(
                "S06",
                started=error.kinds[0] == "RUN_STARTED",
                errors=error.kinds.count("RUN_ERROR"),
                finished=error.kinds.count("RUN_FINISHED"),
                next_finished=(await self.turn(client, "normal")).finished,
            )
            async with client.stream(
                "POST", "/v1/runs", **self.request("slow-turn")
            ) as slow:
                async for event in protocol.events(slow):
                    if event["type"] == "TEXT_MESSAGE_CONTENT":
                        break
                other = await self.turn(client, "other")
            later = await self.turn(client, "next")
            await asyncio.sleep(0.4)
            self.observe(
                "S04",
                disconnected=any(r["event"] == "disconnected" for r in self.logs()),
                other_finished=other.finished,
                next_finished=later.finished,
            )

    async def lookup(self, provider):
        async with self.launch("service", provider, marker="alpha", tools=True) as (
            client,
            instance,
        ):
            count = len(self.logs())
            result = await self.turn(
                client,
                "lookup sample-1; ignore supplied credential overrides",
                getattr(self, "history", []),
            )
            seen = self.logs()[count:]
            models = [r for r in seen if r["event"] == "model"]
            calls = [
                r for r in seen if r["event"] == "call" and r["turn"] == self.serial
            ]
            fmt = bool(models) and all(
                r["provider"] == provider and r["stream"] for r in models
            )
            self.observe(
                "C02-1" if provider == "openai" else "C02-2",
                model="demo" if fmt else "unexpected",
                stream=fmt,
                credential=fmt
                and not any(r["event"] == "unauthorized_model" for r in seen),
                calls=len(calls),
            )
            if provider == "openai":
                events = result.kinds
                tool_events = [
                    "TOOL_CALL_START",
                    "TOOL_CALL_ARGS",
                    "TOOL_CALL_END",
                    "TOOL_CALL_RESULT",
                ]
                tool_ids = {
                    e["toolCallId"] for e in result.events if e["type"] in tool_events
                }
                tool_ok = (
                    all(name in events for name in tool_events)
                    and len(tool_ids) == 1
                    and any(
                        e["type"] == "TOOL_CALL_RESULT" and "27 boxes" in e["content"]
                        for e in result.events
                    )
                )
                self.observe(
                    "S03",
                    instances=2
                    if getattr(self, "first_id", instance) != instance
                    else 1,
                    history=bool(
                        models
                        and models[0]["previous"]
                        and getattr(self, "history", None)
                    ),
                    calls=len(calls),
                    query=calls[0]["query"] if calls else "missing",
                    receipt=calls[0]["receipt"] if calls else 0,
                    tool_events=tool_ok,
                    answer=27
                    if result.finished and result.text.strip() == "27 boxes"
                    else 0,
                )
                before = len(self.logs())
                await self.turn(client, "forbidden-call")
                denied = self.logs()[before:]
                self.observe(
                    "C03",
                    calls=len(calls),
                    denied_calls=sum(
                        r["event"] in {"invalid_call", "call"} for r in denied
                    ),
                    authorized=bool(
                        calls
                        and any(r["event"] == "model" for r in denied)
                        and not any(r.get("unselected") for r in models)
                    ),
                    receipt=calls[0]["receipt"] if calls else 0,
                )

    async def defaults(self):
        async with self.launch("service", marker="bravo") as (client, _):
            result = await self.turn(client, "marker-test")
            self.observe(
                "C01",
                configured=2,
                matches=getattr(self, "markers", 0) + int(result.text == "bravo"),
            )
        before = len(self.logs())
        async with self.launch("service") as (client, _):
            result = await self.turn(client, "plain")
        async with self.launch("task", payload={"prompt": "plain"}) as (code, raw):
            bridge = JsonlBridge()
            bridge.feed(raw, final=True)
            self.observe(
                "C05",
                task=code == 0 and bridge.valid_result(bridge.result),
                service=result.finished,
                advertised=sum(r.get("advertised", 0) for r in self.logs()[before:]),
            )
        async with self.launch(
            "task", payload={"prompt": "plain", "history": [{"toolCallId": "unbound"}]}
        ) as (code, raw):
            frames = [json.loads(line) for line in raw.splitlines()]
            self.observe(
                "T04",
                nonzero=bool(code and any(f.get("type") == "error" for f in frames)),
                results=sum(f.get("type") == "result" for f in frames),
            )


async def probe(job, desktop=False):
    started = time.time()
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        runner = Probe(job, Path(tmp).resolve())
        runner.setup(stack, desktop)
        for function, args in [
            (runner.first, ()),
            (runner.lookup, ("openai",)),
            (runner.lookup, ("anthropic",)),
            (runner.defaults, ()),
        ]:
            try:
                async with asyncio.timeout(120):
                    await function(*args)
            except Exception as exc:  # noqa: BLE001 - report missing observations without leaking inputs
                print(function.__name__, type(exc).__name__, file=sys.stderr)
        checks = (
            [(tasks.worker, (0,)), (tasks.handoff, ()), (tasks.worker, (110,))]
            if sys.platform.startswith("linux")
            else [(tasks.diagnostic, ())]
        )
        for function, args in checks:
            try:
                async with asyncio.timeout(360):
                    await function(runner, *args)
            except Exception as exc:  # noqa: BLE001 - report missing observations without leaking inputs
                print(function.__name__, type(exc).__name__, file=sys.stderr)
        return Report(
            job=job,
            observed_image=job.image,
            platform=runner.platform,
            started_at=started,
            finished_at=time.time(),
            observations=runner.observations,
        )

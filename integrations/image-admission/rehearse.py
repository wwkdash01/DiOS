"""Exercise the complete signed exchange on a throwaway host with synthetic configuration."""

import argparse
import asyncio
import json
import secrets
import sys
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]
from app.config import settings
from app.runtime.execution_revisions import compile_profile, load_profile
from app.runtime.revisions import Revisions
from test_image_admission import AdmissionTests


def require(ok):
    if not ok:
        raise ValueError("inconsistent rehearsal")


async def main(options):
    f = AdmissionTests()
    await f.asyncSetUp()
    f.clock.side_effect = f.original_now
    settings.access_token = secrets.token_urlsafe(32)
    f.headers = {"X-DiOS-Access-Token": settings.access_token}
    try:
        f.raw["launch"].update(
            image=options.image,
            command=["python", "-m", "dual_agent", "task"],
            environment={},
        )
        ref = (
            await Revisions(f.db, "one").create(
                "demo", compile_profile(f.raw), actor="operator"
            )
        )["revision"]["id"]
        _, _, spec, _, _ = await load_profile(f.db, "one", ref)
        f.config["fixture_image"] = options.fixture_image
        f.config["candidates"][0].update(
            revision_ref=ref, image=spec.image, profile_digest=spec.fingerprint()
        )
        f.file.write_text(json.dumps(f.config))
        token = (f.root / "runner.token").resolve()
        key = (f.root / "runner.pem").resolve()
        token.write_text(f.machine)
        key.write_bytes(f.key.as_pem(private=True))
        token.chmod(0o600)
        key.chmod(0o600)
        srv = uvicorn.Server(
            uvicorn.Config(
                f.app, host="127.0.0.1", port=0, log_level="error", lifespan="off"
            )
        )
        task = asyncio.create_task(srv.serve())
        try:
            async with asyncio.timeout(10):
                while not srv.started:
                    await asyncio.sleep(0.1)
            url = "http://127.0.0.1:" + str(srv.servers[0].sockets[0].getsockname()[1])
            result = await f.client.post(
                f.path + "/demo/start",
                headers=f.headers,
                json={"expected_version": 0, "idempotency_key": "probe"},
            )
            require(result.json()["state"] == "queued")
            dst = f.root / "summary.json"
            flags = ["--desktop-relay"] if options.desktop_relay else []
            child = await asyncio.create_subprocess_exec(
                sys.executable,
                str(Path(__file__).with_name("run.py")),
                "--url",
                url,
                "--fixture-image",
                options.fixture_image,
                "--key-file",
                str(key),
                "--token-file",
                str(token),
                *flags,
                "--once",
                "--output",
                str(dst),
            )
            code = await child.wait()
            require(code in (0, 1))
            data = json.loads(dst.read_text())
            current = (await f.client.get(f.path + "/demo", headers=f.headers)).json()
            require(
                data["cases"] == current["cases"]
                and current["state"] == data["state"]
                and current["version"] == 3
            )
            approved = (
                await f.client.get("/api/os/runtime/approved-images", headers=f.headers)
            ).json()["items"]
            require(bool(approved) == (current["state"] == "passed"))
            with options.output.open("x") as stream:
                stream.write(
                    json.dumps(
                        {
                            **data,
                            "approved_count": len(approved),
                            "report_digest": current["report_digest"],
                        },
                        indent=2,
                    )
                    + "\n"
                )
            return code
        finally:
            srv.should_exit = True
            await task
    finally:
        await f.asyncTearDown()
        f.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--fixture-image", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--desktop-relay", action="store_true")
    sys.exit(asyncio.run(main(parser.parse_args())))

"""Dedicated isolated host only. No candidate command, secrets, mounts or URLs from jobs."""

import argparse
import asyncio
import json
import secrets
import sys
import time
from pathlib import Path

import httpx
from joserfc import jwt
from joserfc.jwk import ECKey

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend/tests")]
from app.runtime.image_admission.contract import (
    CHECKS,
    FIXTURES,
    SUITE,
    Job,
    Observation,
    Report,
    contract_digest,
    evaluate,
)
from app.runtime.secret_provider import private_file
from probes import probe


async def execute(job, args):
    if (
        job.fixture_image != args.fixture_image
        or job.contract_digest != contract_digest()
    ):
        raise ValueError("untrusted fixture or contract")
    started = time.time()
    try:
        report = await probe(job, args.desktop_relay)
    except Exception as exc:  # noqa: BLE001 - report missing observations without leaking inputs
        print("probe", type(exc).__name__, file=sys.stderr)
        report = Report(
            job=job,
            observed_image=None,
            platform="unknown/unknown",
            started_at=started,
            finished_at=time.time(),
            observations={
                k: Observation(facts={}, reason="ENVIRONMENT_UNAVAILABLE")
                for k in CHECKS
            },
        )
    return report


def save(report, args, receipt=None):
    state, cases = evaluate(report)
    data = {
        "suite": SUITE,
        "fixtures": FIXTURES,
        "profile_digest": report.job.profile_digest if receipt else None,
        "revision_ref": report.job.revision_ref if receipt else None,
        "contract_digest": contract_digest(),
        "image": report.job.image,
        "observed_image": report.observed_image,
        "fixture_image": report.job.fixture_image,
        "platform": report.platform,
        "started_at": report.started_at,
        "finished_at": report.finished_at,
        "state": state,
        "cases": cases,
        "receipt": receipt,
    }
    if args.output:
        with args.output.open("x") as stream:
            stream.write(json.dumps(data, indent=2) + "\n")
    print(
        json.dumps({"state": state, "cases": {r["id"]: r["state"] for r in cases}}),
        flush=True,
    )
    return 0 if state == "passed" else 1


async def main(args):
    if args.image:
        now = time.time()
        job = Job(
            id="offline",
            profile_id="offline",
            revision_ref="offline",
            scope="offline",
            profile_digest="0" * 64,
            suite=SUITE,
            contract_digest=contract_digest(),
            image=args.image,
            fixture_image=args.fixture_image,
            challenge=secrets.token_hex(),
            issued_at=now,
            deadline=now + 1800,
        )
        return save(await execute(job, args), args)
    url = httpx.URL(args.url)
    if (
        url.userinfo
        or url.query
        or url.fragment
        or url.path != "/"
        or not (
            url.scheme == "https"
            or url.scheme == "http"
            and url.host in {"127.0.0.1", "::1"}
        )
    ):
        raise ValueError("HTTPS origin or loopback HTTP required")
    key = ECKey.import_key(private_file(args.key_file, 8192))
    if not key.is_private or key.curve_name != "P-256":
        raise ValueError
    base = str(url).rstrip("/") + "/api/os/runtime/image-admissions/runner/"
    async with httpx.AsyncClient(trust_env=False, timeout=30, base_url=base) as client:
        while True:
            token = private_file(args.token_file, 4096).decode().strip()
            headers = {"Authorization": "Bearer " + token}
            result = await client.post("claim", headers=headers)
            raw = result.raise_for_status().json()["job"]
            if raw:
                job = Job.model_validate(raw)
                report = await execute(job, args)
                signed = jwt.encode({"alg": "ES256"}, report.model_dump(), key)
                result = await client.post(
                    job.id + "/report", headers=headers, json={"signed": signed}
                )
                code = save(report, args, result.raise_for_status().json())
                if args.once:
                    return code
            elif args.once:
                print("idle")
                return 0
            await asyncio.sleep(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--image", help="Offline diagnostic only")
    mode.add_argument("--url", help="DiOS control origin")
    parser.add_argument("--fixture-image", required=True)
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--desktop-relay", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.url and (
        not args.token_file or not args.key_file or args.output and not args.once
    ):
        parser.error("supply runner files and use --once for output")
    try:
        sys.exit(asyncio.run(main(args)))
    except Exception as exc:  # noqa: BLE001 - report missing observations without leaking inputs
        print("runner", type(exc).__name__, file=sys.stderr)
        sys.exit(2)

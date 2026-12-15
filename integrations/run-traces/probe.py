"""Capture a safe single-call projection and prove cross-user denial."""

import argparse
import asyncio
import json
from pathlib import Path

from lab import environment


async def main(args):
    async with environment(args.image, args.fixture_image, args.desktop_relay) as env:
        item = await env.turn("sample")
        data = await env.trace(item)
        reply = await env.client.post(
            "/v1/agents/demo-front/runs/sample/trace",
            headers=env.headers("sample", "app-a", "demo-front", "u1", "trace"),
            json={"threadId": "u1"},
        )
        if (
            not item["success"]
            or not data["upstream_span_id"]
            or reply.status_code != 404
            or "model" not in data["unknown"]
        ):
            raise ValueError("trace verification failed")
        output = {
            "image": args.image,
            "fixture_image": args.fixture_image,
            "platform": env.platform,
            "desktop": args.desktop_relay,
            "cross_user": reply.status_code,
            "first_ms": item["first_ms"],
            "total_ms": item["total_ms"],
            "trace": data,
        }
        with args.output.open("x") as stream:
            stream.write(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--fixture-image", required=True)
    parser.add_argument("--desktop-relay", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(main(parser.parse_args()))

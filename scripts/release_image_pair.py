"""Make two untagged local test images without pulling or starting a container."""

import argparse
import hashlib
import io
import json
import os
import tarfile

import docker

COMMAND = ["python", "/release-check.py"]
EDITIONS = ("blue", "green")


def source(edition):
    return f'''import hashlib, json, pathlib
edition = "{edition}"
content = hashlib.sha256(pathlib.Path(__file__).read_bytes()).hexdigest()
print(json.dumps(dict(type="session", session_id=edition)))
result = dict(summary="healthy", evidence=["fixture:" + edition], edition=edition, content_digest=content)
print(json.dumps(dict(type="result", session_id=edition, result=result)))
'''.encode()


def describe(image, edition):
    return {
        "id": image.id,
        "edition": edition,
        "content_digest": hashlib.sha256(source(edition)).hexdigest(),
        "layer": image.attrs["RootFS"]["Layers"][-1],
    }


def validate(client, pair):
    base = client.images.get(pair["base"])
    if base.id != pair["base"]:
        raise ValueError("Require a local immutable base")
    for entry, edition in zip(pair["images"], EDITIONS, strict=True):
        image = client.images.get(entry["id"])
        if (
            entry != describe(image, edition)
            or image.attrs["RootFS"]["Layers"][:-1] != base.attrs["RootFS"]["Layers"]
        ):
            raise ValueError("Unexpected test image")
    for field in ("id", "layer", "content_digest"):
        if len({item[field] for item in pair["images"]}) != 2:
            raise ValueError("Release images must differ")


def build(client, base, edition):
    data = source(edition)
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        info = tarfile.TarInfo(COMMAND[-1].lstrip("/"))
        info.mode = 0o444
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    api = client.api
    container = api.create_container(
        base,
        command=COMMAND,
        host_config=api.create_host_config(network_mode="none"),
        use_config_proxy=False,
    )["Id"]
    try:
        api.put_archive(container, "/", archive.getvalue())
        image = client.images.get(api.commit(container)["Id"])
        return describe(image, edition)
    finally:
        api.remove_container(container, v=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    base = parser.parse_args().base
    if not os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock").startswith(
        "unix://"
    ):
        parser.error("Require a local Unix socket")
    client = docker.from_env()
    try:
        image = client.images.get(base)
        config = image.attrs["Config"]
        if image.id != base or config.get("Entrypoint") or config.get("Volumes"):
            parser.error(
                "Use a local immutable Python image without entrypoint or volumes"
            )
        pair = {
            "base": base,
            "images": [build(client, base, item) for item in EDITIONS],
        }
        validate(client, pair)
        print(json.dumps(pair, indent=2))
    finally:
        client.close()

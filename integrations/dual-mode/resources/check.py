"""Check the trusted review assembly, separately from the Worker enforcement path."""

import argparse
import asyncio
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import secrets
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from qualify import PrincipalTests, configure, dump, read_profile
from app.runtime.database import RuntimeErrorCode
from app.runtime.docker_adapter import DockerRuntimeAdapter
from app.runtime.execution_isolation import READONLY
from app.runtime.secret_provider import validate_worker_mounts
from app.runtime.store import digest
from app.services.e2ag import evaluate_work_permission

AGENT = "/opt/dios/agent.json"
SKILLS = "/opt/dios/skills"
SECRET = "/run/secrets/model_key"


def require(condition, code):
    if not condition:
        raise ValueError(code)


def file_digest(path):
    require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1,
            "UNEXPECTED_FILE")
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class Approved:
    profile: str
    agent: str
    skill: str


def validate(path, approved, policy, principal, vault, catalog):
    """Compare with a separately approved snapshot. Never derive approval from an incoming job."""
    profile = json.loads(path.read_bytes())
    name, spec = read_profile(path, value=profile)
    require(name == "review" and spec.fingerprint() == approved.profile, "PROFILE_CHANGED")
    require(spec.read_only_root is True and all(m.read_only is True for m in spec.mounts), "WRITABLE_BIND")
    paths = {m.target: Path(m.source) for m in spec.mounts}
    require(set(paths) == {AGENT, SKILLS}, "UNEXPECTED_MOUNT")
    require(file_digest(paths[AGENT]) == approved.agent, "AGENT_CHANGED")
    skills = paths[SKILLS]
    require(skills.resolve(strict=True) == skills and list(skills.iterdir()) == [skills / "check"],
            "SKILL_SET_CHANGED")
    directory = skills / "check"
    document = directory / "SKILL.md"
    require(not directory.is_symlink() and list(directory.iterdir()) == [document], "SKILL_TREE_CHANGED")
    require(file_digest(document) == approved.skill, "SKILL_CHANGED")
    require(profile["tool_channel"] == dict(tools={"tool-a": "tool-a"}, worker_secret_refs=["model/demo"]),
            "CHANNEL_CHANGED")
    refs = profile["secrets"]
    require(refs == [dict(ref="model/demo", version="v1", target=SECRET)], "SECRET_CHANGED")
    descriptor = policy.admission(name, approved.profile, refs, principal=principal)
    registration = catalog.registration("tool-a")
    require(registration["approval_required"] is True and registration["name"] == "tool-a", "TOOL_CHANGED")
    decision = evaluate_work_permission(descriptor["permissions"], registration["permission"])
    require(decision.permits_execution, "TOOL_NOT_GRANTED")
    mounts = vault.resolve(name, refs)
    validate_worker_mounts(mounts, spec.user)
    return spec, mounts


def probe(client, spec, mounts):
    # Use a separate process to check the Docker mount surface, without a tool socket or network.
    code = """
import errno, json, os
from pathlib import Path
paths = [Path('/opt/dios/agent.json'), Path('/opt/dios/skills/check/SKILL.md'), Path('/run/secrets/model_key')]
if any(k.lower().endswith('_proxy') for k in os.environ): raise ValueError('unexpected proxy')
if os.getuid() != 10001 or Path('/var/run/docker.sock').exists(): raise ValueError('unexpected access')
for path in paths:
    if not os.access(path, os.R_OK): raise ValueError('unreadable')
    try:
        with path.open('ab'): pass
    except OSError as exc:
        if exc.errno not in {errno.EROFS, errno.EACCES}: raise
    else: raise ValueError('writable')
print(json.dumps(dict(uid=os.getuid(), write_denied=len(paths), proxy=False)))
"""
    targets = {m.source: {"bind": m.target, "mode": "ro"} for m in spec.mounts + mounts}
    server = client.containers.run(
        spec.image, ["python", "-c", code], volumes=targets, user=spec.user, network="none", detach=True,
        read_only=True, cap_drop=["ALL"], security_opt=["no-new-privileges:true"], use_config_proxy=False,
    )
    try:
        require(server.wait(timeout=30)["StatusCode"] == 0, "PROBE_FAILED")
        server.reload()
        observed = {m["Destination"]: m["RW"] for m in server.attrs["Mounts"]}
        require(observed == {AGENT: False, SKILLS: False, SECRET: False}, "UNEXPECTED_BIND")
        require(server.attrs["HostConfig"]["NetworkMode"] == "none", "UNEXPECTED_NETWORK")
        return dict(json.loads(server.logs(stdout=True, stderr=False)), writable=observed,
                    network=server.attrs["HostConfig"]["NetworkMode"])
    finally:
        server.remove(force=True)


async def exercise(f, image, client):
    root = f.root
    key = root / "model_key"
    key.write_text(secrets.token_hex(32))
    key.chmod(0o444)
    spec, vault = configure(f, image, "fixture", key, "http://127.0.0.1:8081", secrets.token_urlsafe(32))
    agent = root / "agent.json"
    skill = root / "skills/check/SKILL.md"
    # Reviewed fixture bytes, independent of the files produced by configure().
    approved = Approved(
        spec.fingerprint(),
        "36cc8b93ffa61a060565d023fd97a0907c7f99a7b35a396e7e05f000ed2657df",
        "4e68ab97e533bb0237ac9eea0586885b188590d822c6c7aa1d301518d84fdeb0",
    )
    path = f.profiles / "review.json"
    principal = f.policy.identity_provider().authenticate(f.tokens["a"], "one")
    catalog = f.console.tools.catalog

    def verify():
        return validate(path, approved, f.policy, principal, vault, catalog)

    checked, mounts = verify()
    denied = {}
    result = dict(image=image, checks=denied, profile=approved.profile,
                  agent_sha256=approved.agent, skill_sha256=approved.skill)
    if client:
        result["probe"] = await asyncio.to_thread(probe, client, checked, mounts)

    def expect(name, reason, run=verify):
        try:
            run()
        except (ValueError, RuntimeErrorCode) as exc:
            code = exc.code if isinstance(exc, RuntimeErrorCode) else str(exc)
            require(code == reason, f"{name}: expected {reason}, got {code}")
            denied[name] = code
        else:
            raise AssertionError(name)

    def mutate(file, raw):
        # Trusted fixture publisher replaces the host file without changing its path.
        staged = file.with_suffix(".new")
        staged.write_bytes(raw)
        staged.chmod(0o444)
        staged.replace(file)
        require(read_profile(path)[1].fingerprint() == approved.profile, "CHANGED_SPEC")

    expect("unregistered_candidate", "TOOL_NOT_AVAILABLE", lambda: catalog.registration("tool-b"))
    original = agent.read_bytes()
    for field, value in (("model", "other"), ("base_url", "http://other.invalid/v1"),
                         ("tools", ["tool-a", "tool-b"]), ("skills", ["check", "extra"])):
        mutate(agent, json.dumps(dict(json.loads(original), **{field: value})).encode())
        expect(field, "AGENT_CHANGED")
    mutate(agent, original)
    original = skill.read_bytes()
    mutate(skill, original + b"changed")
    expect("instruction", "SKILL_CHANGED")
    mutate(skill, original)
    extra = root / "skills/other"
    extra.mkdir()
    expect("extra_directory", "SKILL_SET_CHANGED")
    extra.rmdir()
    skill.unlink()
    skill.symlink_to(agent)
    expect("symlink", "UNEXPECTED_FILE")
    mutate(skill, original)
    original = key.read_bytes()
    mutate(key, secrets.token_bytes(32))
    expect("secret_bytes", "SECRET_CONTENT_CHANGED")
    mutate(key, original)
    expect("secret_scope", "SECRET_ACCESS_DENIED", lambda: vault.resolve("other", f.profile["secrets"]))
    original = catalog.path.read_bytes()
    tools = json.loads(original)
    row = tools["tools"]["tool-a"]
    row["enabled"] = False
    dump(catalog.path, tools)
    expect("disabled", "TOOL_NOT_AVAILABLE")
    row.update(enabled=True, url="http://127.0.0.1:8082/mcp")
    dump(catalog.path, tools)
    expect("source", "TOOL_VERSION_NOT_PINNED")
    row["permission"]["resource_version"] = digest({k:v for k,v in row.items() if k not in {"enabled","permission"}})
    dump(catalog.path, tools)
    expect("new_version_without_grant", "TOOL_NOT_GRANTED")
    catalog.path.write_bytes(original)
    original = path.read_bytes()
    changed = json.loads(original)
    changed["tool_channel"]["tools"]["tool-b"] = "tool-b"
    dump(path, changed)
    expect("expanded_channel", "PROFILE_CHANGED")
    changed = json.loads(original)
    changed["launch"]["mounts"][0]["read_only"] = False
    dump(path, changed)
    try:
        await f.console.catalog()
    except RuntimeErrorCode as exc:
        require(exc.code == "PROFILE_REQUIRES_READ_ONLY_MOUNTS", "WRONG_CATALOG_ERROR")
        denied["writable_console_mount"] = exc.code
    else:
        raise AssertionError("Console accepted writable bind")
    changed = dict(json.loads(original), isolation=READONLY)
    dump(path, changed)
    expect("isolation_and_model_network", "EXECUTION_ISOLATION_CONFLICT", lambda: read_profile(path))
    changed["launch"]["network"] = "none"
    dump(path, changed)
    expect("isolation_and_opt_bind", "EXECUTION_ISOLATION_MOUNT_DENIED", lambda: read_profile(path))
    path.write_bytes(original)
    verify()
    return result


async def main(image):
    f = PrincipalTests()
    await f.asyncSetUp()
    client = None
    try:
        if image:
            client = DockerRuntimeAdapter("one").client
            require(client.api.base_url == "http+docker://localhost", "LOCAL_DOCKER_REQUIRED")
            image = client.images.get(image).id
        return await exercise(f, image or "fixture-only", client)
    finally:
        if client:
            client.close()
        await f.asyncTearDown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", help="Also check read-only binds in a trusted local Python image")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(main(args.image)), indent=2))

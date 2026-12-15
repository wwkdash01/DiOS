"""Admit only exact externally tested revisions. Never run candidate code here."""

import hashlib
import hmac
import os
import secrets
from pathlib import Path

from .. import technical_records as ledger
from ..database import RuntimeErrorCode
from ..execution_revisions import load_profile
from ..lifecycle import admission
from ..remote_control import TransactionView
from ..store import digest, identifier
from .contract import SUITE, Config, Job, contract_digest, verify

KIND = "image_admission"
GUARD = "image_guard"


def configuration(scope):
    location = os.environ.get("DIOS_IMAGE_ADMISSION_FILE")
    if not location:
        return None
    try:
        path = Path(location)
        if not path.is_absolute() or not path.is_file() or path.stat().st_size > 262144:
            raise ValueError
        config = Config.model_validate_json(path.read_bytes())
        if config.scope != scope or any(
            len({getattr(x, k) for x in config.candidates}) != len(config.candidates)
            for k in ("id", "revision_ref")
        ):
            raise ValueError
        return config
    except (ValueError, OSError):
        raise RuntimeErrorCode("IMAGE_CATALOG_UNAVAILABLE") from None


def candidates(config):
    return {row.id: row for row in config.candidates} if config else {}


def validate_target(candidate, profile, spec):
    if (
        candidate.profile_id != profile
        or candidate.image != getattr(spec, "image", None)
        or candidate.profile_digest != spec.fingerprint()
    ):
        raise RuntimeErrorCode("IMAGE_REVISION_MISMATCH")


def item(config, candidate, row, now):
    public = {
        **candidate.model_dump(),
        "version": 0,
        "state": "available",
        "reason": None,
        "started_at": None,
        "finished_at": None,
        "platform": None,
        "report_digest": None,
        "cases": [],
        "retryable": False,
    }
    if not row:
        return public
    document = row["document"]
    if document["candidate"] != candidate.model_dump():
        raise RuntimeErrorCode("IMAGE_CANDIDATE_CHANGED")
    public.update(version=row["version"], state=document["state"])
    state = document["state"]
    if state == "running":
        job = document["job"]
        public["started_at"] = job["issued_at"]
        if now > job["deadline"]:
            public.update(state="inconclusive", reason="IMAGE_RUNNER_EXPIRED")
    elif state == "reported":
        try:
            public.update(verify(document["signed"], document["job"], config, now))
            if now - public["finished_at"] > config.max_age_seconds:
                public.update(state="inconclusive", reason="IMAGE_EVIDENCE_EXPIRED")
        except RuntimeErrorCode:
            public.update(state="inconclusive", reason="IMAGE_EVIDENCE_INVALID")
    elif state == "revoked":
        public.update(reason="IMAGE_ADMISSION_REVOKED")
    public["retryable"] = public["state"] in {"inconclusive", "failed", "revoked"}
    return public


async def require_image(c, db, scope, profile, spec, revision_ref):
    config = configuration(scope)
    guarded = await ledger.get(c, scope, GUARD, profile, optional=True)
    targets = [x for x in candidates(config).values() if x.profile_id == profile]
    if not guarded and not targets:
        return
    candidate = next((x for x in targets if x.revision_ref == revision_ref), None)
    if not candidate or not guarded:
        raise RuntimeErrorCode("IMAGE_ADMISSION_REQUIRED")
    validate_target(candidate, profile, spec)
    row = await ledger.get(c, scope, KIND, candidate.id, optional=True)
    if item(config, candidate, row, await db.now(c))["state"] != "passed":
        raise RuntimeErrorCode("IMAGE_ADMISSION_REQUIRED")


class Admissions:
    def __init__(self, db, scope):
        self.db, self.scope = db, scope
        self.config = configuration(scope)
        self.targets = candidates(self.config)

    def candidate(self, key):
        if key not in self.targets:
            raise RuntimeErrorCode("NOT_FOUND")
        return self.targets[key]

    def authenticate(self, token):
        if (
            not self.config
            or not token
            or not hmac.compare_digest(
                hashlib.sha256(token.encode()).hexdigest(),
                self.config.runner_token_sha256,
            )
        ):
            raise RuntimeErrorCode("AUTH_UNAUTHENTICATED")

    async def listing(self, after, limit, console=None):
        rows = []
        async with self.db.read(self.scope) as c:
            now = await self.db.now(c)
            for key, candidate in sorted(self.targets.items()):
                if key <= after or (
                    console
                    and not console.profile_allowed(candidate.profile_id, "run.read")
                ):
                    continue
                row = await ledger.get(c, self.scope, KIND, key, optional=True)
                entry = item(self.config, candidate, row, now)
                if console:
                    if entry["state"] != "passed":
                        continue
                    entry = {
                        k: entry[k]
                        for k in (
                            *candidate.model_dump(),
                            "state",
                            "version",
                            "platform",
                            "finished_at",
                        )
                    }
                    entry["activation"] = "separate_approval_required"
                rows.append(entry)
                if len(rows) > limit:
                    break
        return {
            "items": rows[:limit],
            "next_after": rows[limit - 1]["id"] if len(rows) > limit else None,
        }

    async def show(self, key, version=None):
        candidate = self.candidate(key)
        async with self.db.read(self.scope) as c:
            row = await ledger.get(
                c, self.scope, KIND, key, version, optional=version is None
            )
            return item(self.config, candidate, row, await self.db.now(c))

    async def command(self, key, action, expected_version, idempotency_key):
        candidate = self.candidate(key)
        identifier(idempotency_key)
        request = digest([key, action, expected_version, idempotency_key])
        async with self.db.transaction(self.scope) as c:
            now = await self.db.now(c)
            existing = await ledger.get(
                c, self.scope, KIND, key, expected_version + 1, optional=True
            )
            if existing and existing["document"].get("request") == request:
                return item(self.config, candidate, existing, now)
            row = await ledger.get(c, self.scope, KIND, key, optional=True)
            current = item(self.config, candidate, row, now)
            if current["version"] != expected_version:
                raise RuntimeErrorCode("VERSION_CONFLICT")
            if action == "revoke":
                if current["state"] != "passed":
                    raise RuntimeErrorCode("IMAGE_NOT_APPROVED")
                state = "revoked"
            else:
                if not await admission(c, self.scope):
                    raise RuntimeErrorCode("RUNTIME_DRAINING")
                if not (
                    action == "start"
                    and row is None
                    or action == "retry"
                    and current["retryable"]
                ):
                    raise RuntimeErrorCode("IMAGE_ADMISSION_NOT_RETRYABLE")
                bound = TransactionView(self.db, c, self.scope)
                _, profile, spec, _, _ = await load_profile(
                    bound, self.scope, candidate.revision_ref
                )
                validate_target(candidate, profile, spec)
                if not await ledger.get(c, self.scope, GUARD, profile, optional=True):
                    await ledger.append(
                        c,
                        self.db,
                        self.scope,
                        GUARD,
                        profile,
                        {"required": True},
                        "operator",
                    )
                state = "queued"
            updated = await ledger.append(
                c,
                self.db,
                self.scope,
                KIND,
                key,
                {
                    "state": state,
                    "candidate": candidate.model_dump(),
                    "request": request,
                },
                "operator",
                expected_version,
            )
            return item(self.config, candidate, updated, now)

    async def claim(self):
        async with self.db.transaction(self.scope) as c:
            if not await admission(c, self.scope):
                raise RuntimeErrorCode("RUNTIME_DRAINING")
            for key, candidate in sorted(self.targets.items()):
                row = await ledger.get(c, self.scope, KIND, key, optional=True)
                if not row or row["document"]["state"] != "queued":
                    continue
                now = await self.db.now(c)
                item(self.config, candidate, row, now)
                job = Job(
                    **candidate.model_dump(),
                    scope=self.scope,
                    challenge=secrets.token_hex(32),
                    issued_at=now,
                    deadline=now + 1800,
                    suite=SUITE,
                    contract_digest=contract_digest(),
                    fixture_image=self.config.fixture_image,
                ).model_dump()
                await ledger.append(
                    c,
                    self.db,
                    self.scope,
                    KIND,
                    key,
                    {
                        "candidate": candidate.model_dump(),
                        "state": "running",
                        "job": job,
                    },
                    "image-runner",
                    row["version"],
                )
                return job
            return None

    async def finish(self, key, signed):
        candidate = self.candidate(key)
        async with self.db.transaction(self.scope) as c:
            row = await ledger.get(c, self.scope, KIND, key)
            now = await self.db.now(c)
            doc = row["document"]
            if doc.get("signed") == signed:
                return item(self.config, candidate, row, now)
            if item(self.config, candidate, row, now)["state"] != "running":
                raise RuntimeErrorCode("IMAGE_CLAIM_EXPIRED")
            verify(signed, doc["job"], self.config, now)
            updated = await ledger.append(
                c,
                self.db,
                self.scope,
                KIND,
                key,
                {**doc, "signed": signed, "state": "reported"},
                "image-runner",
                row["version"],
            )
            return item(self.config, candidate, updated, now)

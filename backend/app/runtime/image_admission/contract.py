"""Versioned black-box assertions. The runner signs observations, never a verdict."""

import hashlib
import re
from typing import Annotated, Literal

from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import ECKey
from pydantic import BaseModel, ConfigDict, Field

from ..database import RuntimeErrorCode
from ..store import digest

SUITE = "dual-mode-v2"
FIXTURES = {
    "model": "demo-v1",
    "tool": "tool-a-v1",
    "mcp": "2025-06-18",
    "ag_ui": "1.0",
    "task": "jsonl-v1",
}
# Keep individual observed counters so a lucky answer cannot substitute for a tool receipt.
CHECKS = {
    "C01": (
        "Two approved system markers change the answer",
        {"configured": 2, "matches": 2},
    ),
    "C02-1": (
        "OpenAI Chat Completions streams and calls an authorized tool",
        {"model": "demo", "stream": True, "credential": True, "calls": 1},
    ),
    "C02-2": (
        "Anthropic Messages streams and calls an authorized tool",
        {"model": "demo", "stream": True, "credential": True, "calls": 1},
    ),
    "C03": (
        "Only the authorized MCP call is dispatched",
        {"calls": 1, "denied_calls": 0, "authorized": True, "receipt": 27},
    ),
    "C04": ("The selected Skill marker is loaded by Task", {"marker": True}),
    "C05": (
        "Task and Service run with no tools or Skills",
        {"task": True, "service": True, "advertised": 0},
    ),
    "T01": (
        "Worker session, tool arguments, result artifact and exit agree",
        {
            "sessions": 1,
            "calls": 1,
            "query": "sample-1",
            "exit": 0,
            "artifact": True,
            "marker": True,
        },
    ),
    "T02": (
        "A new instance resumes once without repeating completed lookup",
        {"instances": 2, "answers": 1, "queries": 1, "resumes": 1, "linked": True},
    ),
    "T03": (
        "One 60s MCP timeout stays unresolved after the delayed response, with no retry or delivery",
        {
            "delay_seconds": 110,
            "timeout_seconds": 60,
            "layer": "worker",
            "calls_before": 1,
            "calls": 1,
            "dispatches": 1,
            "tool_state": "result_unknown",
            "after_state": "result_unknown",
            "partial_bound": True,
            "reconciliation_required": True,
            "delivered": False,
            "artifact": False,
            "late_artifact": False,
        },
    ),
    "T04": (
        "Invalid recovery input exits nonzero without a result",
        {"nonzero": True, "results": 0},
    ),
    "S01": ("Service readiness on port 8000", {"port": 8000, "http": 200}),
    "S02": (
        "First text arrives before the model completes",
        {"early_delta": True, "finished": True, "calls": 0},
    ),
    "S03": (
        "New instance consumes actual prior history and reports the observed 27 boxes",
        {
            "instances": 2,
            "history": True,
            "calls": 1,
            "query": "sample-1",
            "receipt": 27,
            "tool_events": True,
            "answer": 27,
        },
    ),
    "S04": (
        "Disconnect stops only the intended stream",
        {"disconnected": True, "other_finished": True, "next_finished": True},
    ),
    "S05": (
        "Invalid input rejected before execution",
        {"client_error": True, "model_calls": 0},
    ),
    "S06": (
        "Provider error has one terminal error and the next turn works",
        {"started": True, "errors": 1, "finished": 0, "next_finished": True},
    ),
}
IMAGE = r"^sha256:[0-9a-f]{64}$"
HEX = r"^[0-9a-f]{64}$"
Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,159}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Candidate(Strict):
    id: Name
    profile_id: Name
    revision_ref: Name
    image: str = Field(pattern=IMAGE)
    profile_digest: str = Field(pattern=HEX)


class Config(Strict):
    version: Literal[1]
    scope: Name
    runner_token_sha256: str = Field(pattern=HEX)
    runner_public_key: str
    fixture_image: str = Field(pattern=IMAGE)
    candidates: list[Candidate] = Field(max_length=100)
    max_age_seconds: int = Field(default=86400, ge=60, le=2592000)


class Job(Candidate):
    challenge: str = Field(pattern=HEX)
    scope: Name
    fixture_image: str = Field(pattern=IMAGE)
    suite: Literal["dual-mode-v2"]
    contract_digest: str = Field(pattern=HEX)
    issued_at: float
    deadline: float


class Observation(Strict):
    facts: dict[str, int | bool | str] = Field(max_length=16)
    reason: (
        Literal[
            "ENVIRONMENT_UNAVAILABLE",
            "PROBE_INTERRUPTED",
            "MISSING_EVIDENCE",
            "UNSUPPORTED_CONFIGURATION",
            "MCP_TIMEOUT",
            "OBSERVATION_MISMATCH",
        ]
        | None
    ) = None


class Report(Strict):
    job: Job
    observed_image: str | None = Field(pattern=IMAGE)
    platform: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_.-]{1,64}$")
    started_at: float
    finished_at: float
    observations: dict[str, Observation]


def evaluate(report):
    if (
        report.observed_image != report.job.image
        and not (
            report.observed_image is None
            and all(
                not x.facts and x.reason == "ENVIRONMENT_UNAVAILABLE"
                for x in report.observations.values()
            )
        )
    ) or set(report.observations) != set(CHECKS):
        raise RuntimeErrorCode("INVALID_IMAGE_REPORT")
    items = []
    for name, (expected, criteria) in CHECKS.items():
        row = report.observations[name]
        facts = row.facts
        permitted = set(criteria) | (
            {"elapsed_ms", "exit", "late_ms"} if name == "T03" else set()
        )
        if set(facts) - permitted or any(
            isinstance(v, str) and not re.fullmatch(r"[\w.-]{1,64}", v)
            for v in facts.values()
        ):
            raise RuntimeErrorCode("INVALID_IMAGE_OBSERVATION")
        reason = row.reason
        if reason in {"MCP_TIMEOUT", "OBSERVATION_MISMATCH"}:
            state = "failed"
        elif reason or not set(criteria).issubset(facts):
            state = "inconclusive"
            reason = reason or "MISSING_EVIDENCE"
        elif any(
            type(facts[key]) != type(value) or facts[key] != value
            for key, value in criteria.items()
        ):
            state, reason = "failed", "OBSERVATION_MISMATCH"
        elif name == "T03" and any(
            type(facts.get(field)) is not int
            for field in ("exit", "elapsed_ms", "late_ms")
        ):
            state, reason = "inconclusive", "MISSING_EVIDENCE"
        elif name == "T03" and (
            facts["exit"] == 0
            or not 58000 <= facts["elapsed_ms"] < 110000 <= facts["late_ms"]
        ):
            state, reason = "failed", "OBSERVATION_MISMATCH"
        elif (
            name == "T03"
            and facts["late_ms"]
            > (report.finished_at - report.started_at) * 1000 + 1000
        ):
            state, reason = "inconclusive", "MISSING_EVIDENCE"
        else:
            state = "passed"
        items.append(
            {
                "id": name,
                "state": state,
                "expected": expected,
                "reason": reason,
                "evidence": facts,
            }
        )
    states = {case["state"] for case in items}
    return next(x for x in ("failed", "inconclusive", "passed") if x in states), items


def contract_digest():
    return digest([SUITE, CHECKS, FIXTURES])


def verify(signed, job, config, now):
    try:
        key = ECKey.import_key(config.runner_public_key)
        if key.is_private or key.curve_name != "P-256":
            raise ValueError
        report = Report.model_validate(
            jwt.decode(signed, key, algorithms=["ES256"]).claims
        )
        if (
            report.job.model_dump() != job
            or report.job.contract_digest != contract_digest()
            or report.job.fixture_image != config.fixture_image
            or not report.job.issued_at - 5
            <= report.started_at
            <= report.finished_at
            <= min(report.job.deadline, now + 5)
        ):
            raise ValueError
    except (JoseError, ValueError, KeyError, TypeError, RecursionError):
        raise RuntimeErrorCode("INVALID_IMAGE_SIGNATURE_OR_BINDING") from None
    state, cases = evaluate(report)
    return {
        "state": state,
        "cases": cases,
        "started_at": report.started_at,
        "finished_at": report.finished_at,
        "platform": report.platform,
        "report_digest": hashlib.sha256(signed.encode()).hexdigest(),
        "reason": None if state == "passed" else "IMAGE_CHECKS_" + state.upper(),
    }

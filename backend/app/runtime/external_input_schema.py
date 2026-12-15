"""Additive, scoped external input and history for sequential handoffs."""

import hashlib
from pathlib import Path

from sqlalchemy import JSON as J
from sqlalchemy import Column as C
from sqlalchemy import Float as F
from sqlalchemy import (
    Index,
    MetaData,
    Table,
    UniqueConstraint,
    inspect,
    select,
)
from sqlalchemy import Integer as I
from sqlalchemy import String as S

from .database import RuntimeErrorCode

metadata = MetaData()
versions = Table(
    "runtime_external_input_schema",
    metadata,
    C("version", I, primary_key=True),
    C("checksum", S(64), nullable=False),
)

questions = Table(
    "runtime_external_inputs",
    metadata,
    C("id", S(64), primary_key=True),
    C("scope", S(160), nullable=False),
    C("run_id", S(64), nullable=False),
    C("attempt_id", S(64), nullable=False),
    C("session_id", S(160), nullable=False),
    C("authorization_epoch", I, nullable=False),
    C("profile_digest", S(64), nullable=False),
    C("snapshot", J, nullable=False),
    C("snapshot_digest", S(64), nullable=False),
    C("expires_at", F, nullable=False),
    C("created_at", F, nullable=False),
    C("reply", J),
    C("replied_at", F),
    C("sequence", I, nullable=False),
    C("reply_key", S(160)),
    UniqueConstraint("scope", "run_id", "reply_key", name="uq_external_input_reply"),
    UniqueConstraint("scope", "run_id", "sequence", name="uq_external_input_run"),
)
Index("ix_input_timeout", questions.c.scope, questions.c.expires_at)
CHECKSUM = hashlib.sha256(
    Path(__file__).read_text(encoding="utf-8").encode()
).hexdigest()


async def check(c):
    tables = set(await c.run_sync(lambda s: inspect(s).get_table_names()))
    if not tables.intersection(metadata.tables):
        return False
    if not set(metadata.tables).issubset(tables):
        raise RuntimeErrorCode("EXTERNAL_INPUT_SCHEMA_INCOMPLETE")
    rows = (await c.execute(select(versions))).mappings().all()
    if len(rows) != 1 or rows[0]["version"] != 1 or rows[0]["checksum"] != CHECKSUM:
        raise RuntimeErrorCode("EXTERNAL_INPUT_SCHEMA_INCOMPATIBLE")
    return True


async def require(c):
    if not await check(c):
        raise RuntimeErrorCode("EXTERNAL_INPUT_MIGRATION_REQUIRED")


async def migrate(c):
    if await check(c):
        return False
    await c.run_sync(metadata.create_all)
    await c.execute(versions.insert().values(version=1, checksum=CHECKSUM))
    return True

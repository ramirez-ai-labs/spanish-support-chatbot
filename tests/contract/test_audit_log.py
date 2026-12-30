"""Contract for AuditLog: every adapter must pass every test here.

The Neon adapter inserts as `audit_writer` against the real Postgres from conftest.py, so migration
0006's append-only grant is part of what's tested; without TEST_DATABASE_URL, those cases skip.
"""

import dataclasses
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest

from adapters.shared.memory_audit import MemoryAuditLog
from adapters.shared.neon_audit import NeonAuditLog
from core.actions import AuditRecord, AuditUnavailable
from core.ports import AuditLog
from tests.contract.conftest import as_role

RECORD = AuditRecord(
    action_id="c" * 32,
    actor_sub="test-sub-alice",
    actor_tier="step_up",
    auth_time=1_767_000_000,
    tool="block_card",
    target="*4417",
    arguments_sha256="d" * 64,
    decision="confirmed",
    reason=None,
    cloud="local",
    trace_id="e" * 32,
)


@dataclasses.dataclass
class Adapter:
    log: AuditLog
    rows: Callable[[], list[tuple[Any, ...]]]


@pytest.fixture
def neon(database: str) -> Iterator[Adapter]:
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute("truncate audit_log")

    def rows() -> list[tuple[Any, ...]]:
        with psycopg.connect(database) as conn:
            return conn.execute(
                "select action_id, decision, reason, target, extract(epoch from auth_time)::bigint"
                " from audit_log order by id"
            ).fetchall()

    yield Adapter(NeonAuditLog(as_role(database, "audit_writer")), rows)


def memory(request: pytest.FixtureRequest) -> Adapter:
    log = MemoryAuditLog()
    return Adapter(
        log,
        lambda: [(r.action_id, r.decision, r.reason, r.target, r.auth_time) for r in log.records],
    )


ADAPTERS: list[Any] = [
    pytest.param(memory, id="memory"),
    pytest.param(lambda request: request.getfixturevalue("neon"), id="neon"),
]


@pytest.fixture(params=ADAPTERS)
def adapter(request: pytest.FixtureRequest) -> Adapter:
    build: Callable[[pytest.FixtureRequest], Adapter] = request.param
    return build(request)


def test_a_record_is_stored_with_its_decision(adapter: Adapter) -> None:
    adapter.log.record(RECORD)
    adapter.log.record(dataclasses.replace(RECORD, decision="failed", reason="card_not_found"))

    assert adapter.rows() == [
        ("c" * 32, "confirmed", None, "*4417", 1_767_000_000),
        ("c" * 32, "failed", "card_not_found", "*4417", 1_767_000_000),
    ]


def test_a_row_that_is_not_stored_raises(database: str) -> None:
    # A role that may not insert: the write fails, and the caller must hear about it.
    log = NeonAuditLog(as_role(database, "indexer"))
    with pytest.raises(AuditUnavailable):
        log.record(RECORD)


def test_the_memory_log_can_fail_like_a_real_one() -> None:
    log = MemoryAuditLog()
    log.fail = True
    with pytest.raises(AuditUnavailable):
        log.record(RECORD)

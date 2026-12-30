"""Migration 0006: the action functions and the audit log, against conftest.py's real Postgres.

Each case runs as the role it's about, so the grants are what's tested: the API's role changes the
bank only through the two functions, and only for the owner it names; the audit role can only add
rows. Without TEST_DATABASE_URL, these cases skip. Synthetic data only.
"""

from collections.abc import Iterator

import psycopg
import pytest

from tests.contract.conftest import as_role

ALICE, BOB = "test-sub-alice", "test-sub-bob"
AUDIT_ROW = {
    "action_id": "a" * 32,
    "actor_sub": ALICE,
    "actor_tier": "step_up",
    "tool": "block_card",
    "target": "*4417",
    "arguments_sha256": "b" * 64,
    "decision": "confirmed",
    "reason": None,
    "cloud": "local",
    "trace_id": None,
}
INSERT_AUDIT = (
    "insert into audit_log (action_id, actor_sub, actor_tier, auth_time, tool, target,"
    " arguments_sha256, decision, reason, cloud, trace_id) values (%(action_id)s, %(actor_sub)s,"
    " %(actor_tier)s, now(), %(tool)s, %(target)s, %(arguments_sha256)s, %(decision)s,"
    " %(reason)s, %(cloud)s, %(trace_id)s)"
)


@pytest.fixture
def bank(database: str) -> Iterator[str]:
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute("truncate bank.cards, bank.tickets, audit_log")
        for sub, last4, status in ((ALICE, "4417", "active"), (BOB, "9999", "active")):
            conn.execute(
                "insert into bank.cards (owner_sub, market, kind, last4, status, expires_on)"
                " values (%s, 'US', 'debit', %s, %s, '2030-01-31')",
                (sub, last4, status),
            )
    yield database


def status_of(database: str, sub: str, last4: str) -> str:
    with psycopg.connect(database) as conn:
        row = conn.execute(
            "select status from bank.cards where owner_sub = %s and last4 = %s", (sub, last4)
        ).fetchone()
    assert row is not None
    return str(row[0])


def block(database: str, sub: str, last4: str) -> str:
    with psycopg.connect(as_role(database, "app_gcp"), autocommit=True) as conn:
        row = conn.execute("select bank.block_card(%s, %s)", (sub, last4)).fetchone()
    assert row is not None
    return str(row[0])


def test_the_api_blocks_its_callers_own_card(bank: str) -> None:
    assert block(bank, ALICE, "4417") == "blocked"
    assert status_of(bank, ALICE, "4417") == "blocked"


def test_blocking_twice_says_so_and_changes_nothing(bank: str) -> None:
    block(bank, ALICE, "4417")
    assert block(bank, ALICE, "4417") == "already_blocked"


def test_another_owners_card_is_simply_not_found(bank: str) -> None:
    assert block(bank, ALICE, "9999") == "not_found"
    assert status_of(bank, BOB, "9999") == "active"


def test_a_sub_is_matched_exactly_never_as_a_pattern(bank: str) -> None:
    assert block(bank, "test-sub-%", "4417") == "not_found"
    assert block(bank, "' or '1'='1", "9999") == "not_found"
    assert status_of(bank, BOB, "9999") == "active"


def test_the_api_opens_a_ticket_for_its_caller(bank: str) -> None:
    with psycopg.connect(as_role(bank, "app_gcp"), autocommit=True) as conn:
        row = conn.execute("select bank.open_ticket(%s, 'MX', 'card')", (ALICE,)).fetchone()
    assert row is not None
    reference = str(row[0])
    with psycopg.connect(bank) as conn:
        stored = conn.execute(
            "select owner_sub, market, topic, status from bank.tickets where reference = %s",
            (reference,),
        ).fetchone()
    assert reference.startswith("T-") and len(reference) == 10
    assert stored == (ALICE, "MX", "card", "open")


def test_a_ticket_with_a_topic_outside_the_list_stores_nothing(bank: str) -> None:
    with (
        psycopg.connect(as_role(bank, "app_gcp"), autocommit=True) as conn,
        pytest.raises(psycopg.errors.CheckViolation),
    ):
        conn.execute("select bank.open_ticket(%s, 'MX', 'please call me')", (ALICE,))
    with psycopg.connect(bank) as conn:
        assert conn.execute("select count(*) from bank.tickets").fetchone() == (0,)


def test_the_api_still_cannot_write_bank_tables_directly(bank: str) -> None:
    statements = (
        "update bank.cards set status = 'blocked'",
        "insert into bank.tickets (reference, owner_sub, market, topic)"
        " values ('T-00000000', 'x', 'US', 'card')",
        "select * from bank.tickets",
        "delete from bank.tickets",
    )
    for statement in statements:
        with (
            psycopg.connect(as_role(bank, "app_gcp")) as conn,
            pytest.raises(psycopg.errors.InsufficientPrivilege),
        ):
            conn.execute(statement)


@pytest.mark.parametrize("role", ["indexer", "audit_writer"])
def test_no_other_app_role_may_run_the_actions(bank: str, role: str) -> None:
    with (
        psycopg.connect(as_role(bank, role)) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute("select bank.block_card(%s, '4417')", (ALICE,))


def test_the_audit_role_adds_rows(bank: str) -> None:
    with psycopg.connect(as_role(bank, "audit_writer"), autocommit=True) as conn:
        conn.execute(INSERT_AUDIT, AUDIT_ROW)
    with psycopg.connect(bank) as conn:
        assert conn.execute("select decision, target from audit_log").fetchall() == [
            ("confirmed", "*4417")
        ]


@pytest.mark.parametrize(
    "statement",
    [
        "select * from audit_log",
        "update audit_log set decision = 'declined'",
        "delete from audit_log",
    ],
)
def test_the_audit_log_is_append_only_for_the_audit_role(bank: str, statement: str) -> None:
    with psycopg.connect(as_role(bank, "audit_writer"), autocommit=True) as conn:
        conn.execute(INSERT_AUDIT, AUDIT_ROW)
    with (
        psycopg.connect(as_role(bank, "audit_writer")) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute(statement)


@pytest.mark.parametrize("role", ["app_gcp", "indexer", "usage_writer"])
def test_other_app_roles_cannot_touch_the_audit_log(bank: str, role: str) -> None:
    with psycopg.connect(bank, autocommit=True) as conn:
        conn.execute(f"alter role {role} with login")  # fixed names, not input
    with (
        psycopg.connect(as_role(bank, role)) as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute(INSERT_AUDIT, AUDIT_ROW)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("action_id", "not-hex"),
        ("actor_tier", "anonymous"),  # anonymous callers can't propose actions
        ("arguments_sha256", "short"),
        ("decision", "approved"),
        ("reason", "Free text, which could quote the customer"),
        ("target", "4417 4417 4417 4417 4417 4417 4417"),  # longer than any masked target
    ],
)
def test_the_audit_log_refuses_values_outside_its_shape(bank: str, column: str, value: str) -> None:
    with psycopg.connect(bank) as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(INSERT_AUDIT, {**AUDIT_ROW, column: value})

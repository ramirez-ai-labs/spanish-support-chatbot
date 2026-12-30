"""Contract for TicketStore: every adapter must pass every test here.

The Neon adapter runs `bank.open_ticket` as `app_gcp` against the real Postgres from conftest.py, so
migration 0006's grants are part of what's tested; without TEST_DATABASE_URL, those cases skip.
"""

import re
from collections.abc import Callable, Iterator
from typing import Any

import psycopg
import pytest

from adapters.shared.memory_tickets import MemoryTicketStore
from adapters.shared.neon_tickets import NeonTicketStore
from core.ports import TicketStore
from tests.contract.conftest import as_role

ALICE = "test-sub-alice"


@pytest.fixture
def neon(database: str) -> Iterator[TicketStore]:
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute("truncate bank.tickets")
    yield NeonTicketStore(as_role(database, "app_gcp"))


ADAPTERS: list[Any] = [
    pytest.param(lambda request: MemoryTicketStore(), id="memory"),
    pytest.param(lambda request: request.getfixturevalue("neon"), id="neon"),
]


@pytest.fixture(params=ADAPTERS)
def store(request: pytest.FixtureRequest) -> TicketStore:
    build: Callable[[pytest.FixtureRequest], TicketStore] = request.param
    return build(request)


def test_a_ticket_gets_a_short_reference(store: TicketStore) -> None:
    assert re.fullmatch(r"T-[0-9A-F]{8}", store.open(ALICE, "MX", "card"))


def test_every_ticket_gets_its_own_reference(store: TicketStore) -> None:
    assert len({store.open(ALICE, "MX", "payment") for _ in range(5)}) == 5


def test_a_topic_outside_the_list_is_refused(store: TicketStore) -> None:
    with pytest.raises(Exception):  # noqa: B017 - each store refuses in its own way
        store.open(ALICE, "MX", "llámame al 555 0100")

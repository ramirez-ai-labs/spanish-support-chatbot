"""Contract for HandoffQueue: every adapter must pass every test here.

To add an adapter (Cosmos DB in M7, DynamoDB in M8), add one entry to ADAPTERS. Firestore runs
against the emulator when FIRESTORE_EMULATOR_HOST is set, as in CI (see test_session_store.py).
All values are synthetic.
"""

import dataclasses
import os
import uuid
from collections.abc import Callable
from typing import Any

import pytest

from adapters.shared.memory_handoffs import MemoryHandoffQueue
from core.handoff import HandoffTicket
from core.ports import HandoffQueue
from core.sessions import Turn


def firestore_queue() -> HandoffQueue:
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST is not set; start the emulator")
    from google.cloud import firestore

    from adapters.gcp.firestore_handoffs import FirestoreHandoffQueue

    client = firestore.Client(project="demo-handoffs")
    return FirestoreHandoffQueue(client, collection=f"handoffs-{uuid.uuid4().hex}")


ADAPTERS: list[Any] = [
    pytest.param(MemoryHandoffQueue, id="memory"),
    pytest.param(firestore_queue, id="firestore"),
]


@pytest.fixture(params=ADAPTERS)
def queue(request: pytest.FixtureRequest) -> HandoffQueue:
    build: Callable[[], HandoffQueue] = request.param
    return build()


def ticket(n: int, **changes: Any) -> HandoffTicket:
    base = HandoffTicket(
        id=f"{n:032x}",
        reference=f"H-{n:08X}",
        sub="test-sub-alice",
        market="MX",
        reason="asked_for_person",
        created_at=1_800_000_000.0 + n,
        transcript=[Turn("¿Puedo hablar con un agente, <PERSON_1>?", "Claro.")],
    )
    return dataclasses.replace(base, **changes)


def test_a_ticket_comes_back_unchanged(queue: HandoffQueue) -> None:
    queue.put(ticket(1))

    assert queue.open_tickets(10) == [ticket(1)]


def test_open_tickets_come_newest_first_up_to_the_limit(queue: HandoffQueue) -> None:
    for n in (1, 3, 2):
        queue.put(ticket(n))

    assert [t.reference for t in queue.open_tickets(2)] == ["H-00000003", "H-00000002"]


def test_closed_tickets_are_left_out(queue: HandoffQueue) -> None:
    queue.put(ticket(1))
    queue.put(ticket(2, status="closed"))

    assert [t.reference for t in queue.open_tickets(10)] == ["H-00000001"]


def test_a_ticket_without_a_market_is_kept_as_such(queue: HandoffQueue) -> None:
    queue.put(ticket(1, market=None, transcript=[]))

    assert queue.open_tickets(1) == [ticket(1, market=None, transcript=[])]

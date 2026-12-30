"""HandoffQueue in memory, for tests and local runs. Tickets go through plain data, as a real store
keeps them."""

import dataclasses
import threading

from core.handoff import HandoffTicket
from core.sessions import Turn


class MemoryHandoffQueue:
    def __init__(self) -> None:
        self._tickets: dict[str, dict[str, object]] = {}
        self._lock = threading.Lock()

    def put(self, ticket: HandoffTicket) -> None:
        with self._lock:
            self._tickets[ticket.id] = dataclasses.asdict(ticket)

    def open_tickets(self, limit: int) -> list[HandoffTicket]:
        with self._lock:
            records = list(self._tickets.values())
        tickets = [from_record(r) for r in records if r["status"] == "open"]
        return sorted(tickets, key=lambda t: t.created_at, reverse=True)[:limit]


def from_record(record: dict[str, object]) -> HandoffTicket:
    turns = record["transcript"]
    assert isinstance(turns, list)
    return HandoffTicket(
        id=str(record["id"]),
        reference=str(record["reference"]),
        sub=str(record["sub"]),
        market=None if record["market"] is None else str(record["market"]),
        reason=str(record["reason"]),
        created_at=float(record["created_at"]),  # type: ignore[arg-type]
        transcript=[Turn(t["question"], t["answer"]) for t in turns],
        status=str(record["status"]),
    )

"""TicketStore in memory, for tests and local runs: the same contract as Neon's bank.tickets."""

import secrets
import threading

from core.tickets import TOPICS


class MemoryTicketStore:
    def __init__(self) -> None:
        self.tickets: dict[str, tuple[str, str, str]] = {}  # reference -> (sub, market, topic)
        self._lock = threading.Lock()

    def open(self, sub: str, market: str, topic: str) -> str:
        if topic not in TOPICS:  # as the table's check refuses it
            raise ValueError("topic outside the list")
        reference = f"T-{secrets.token_hex(4).upper()}"
        with self._lock:
            self.tickets[reference] = (sub, market, topic)
        return reference

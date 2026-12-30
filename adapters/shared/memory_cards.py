"""CardStore in memory, for tests and local runs: the same contract as Neon's bank.cards."""

import dataclasses
import threading
from collections.abc import Iterable

from core.cards import Card


class MemoryCardStore:
    def __init__(self, cards: Iterable[tuple[str, Card]] = ()) -> None:
        """`cards` are (owner sub, card) pairs."""
        self._cards: list[tuple[str, Card]] = list(cards)
        self._lock = threading.Lock()

    def cards_of(self, sub: str) -> list[Card]:
        with self._lock:
            mine = [card for owner, card in self._cards if owner == sub]
        return sorted(mine, key=lambda card: (card.kind, card.last4))

    def block(self, sub: str, last4: str) -> str:
        with self._lock:
            for i, (owner, card) in enumerate(self._cards):
                if owner == sub and card.last4 == last4:
                    if card.status == "blocked":
                        return "already_blocked"
                    self._cards[i] = (owner, dataclasses.replace(card, status="blocked"))
                    return "blocked"
        return "not_found"

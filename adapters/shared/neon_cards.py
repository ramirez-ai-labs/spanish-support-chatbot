"""CardStore over Neon's `bank.cards` (migrations 0005 and 0006), as the `app_gcp` role.

Reads are by owner only, so a customer's own `sub` is the only way to any card. The role can't
write the table: blocking goes through `bank.block_card`, which changes only the named owner's card.
"""

from adapters.shared.neon_connection import NeonConnection
from core.cards import Card

QUERY = """
select last4, kind, status, expires_on, market
from bank.cards
where owner_sub = %s
order by kind, last4
"""

BLOCK = "select bank.block_card(%s, %s)"


class NeonCardStore:
    def __init__(self, url: str, connect_timeout: int = 15) -> None:
        self._db = NeonConnection(url, connect_timeout)

    def cards_of(self, sub: str) -> list[Card]:
        rows = self._db.execute(QUERY, (sub,))
        return [Card(str(r[0]), str(r[1]), str(r[2]), r[3], str(r[4])) for r in rows]

    def block(self, sub: str, last4: str) -> str:
        ((outcome,),) = self._db.execute(BLOCK, (sub, last4))
        return str(outcome)

"""TicketStore over Neon's `bank.tickets` (migration 0006), as the `app_gcp` role.

The role can't write the table: it runs `bank.open_ticket`, which stores the ticket for the named
owner only, with a topic from the table's fixed list.
"""

from adapters.shared.neon_connection import NeonConnection

OPEN = "select bank.open_ticket(%s, %s, %s)"


class NeonTicketStore:
    def __init__(self, url: str, connect_timeout: int = 15) -> None:
        self._db = NeonConnection(url, connect_timeout)

    def open(self, sub: str, market: str, topic: str) -> str:
        ((reference,),) = self._db.execute(OPEN, (sub, market, topic))
        return str(reference)

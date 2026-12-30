"""HandoffQueue on Firestore: one document per ticket, in the project's `(default)` database.

Tickets are few (one per customer who asks for a person), so the free tier's reads and writes are
untouched by them. The queue is read newest first, ordered by `created_at` alone, which Firestore's
automatic single-field index serves without a composite index; open tickets are picked out after.
Errors from the client or its credentials are raised as they are: `core.handoff` logs their type,
never a ticket.

With FIRESTORE_EMULATOR_HOST set, the client uses the emulator, as the contract tests do.
"""

import dataclasses
from typing import Any

from google.cloud import firestore

from adapters.shared.memory_handoffs import from_record
from core.handoff import HandoffTicket

COLLECTION = "handoffs"
TIMEOUT_SECONDS = 5.0
OPEN_SCAN = 4  # reads up to this many times `limit`, newest first, to find the open ones


class FirestoreHandoffQueue:
    def __init__(self, client: firestore.Client, collection: str = COLLECTION) -> None:
        self._tickets = client.collection(collection)

    def put(self, ticket: HandoffTicket) -> None:
        record: dict[str, Any] = dataclasses.asdict(ticket)
        self._tickets.document(ticket.id).create(record, timeout=TIMEOUT_SECONDS)

    def open_tickets(self, limit: int) -> list[HandoffTicket]:
        snapshots = (
            self._tickets.order_by("created_at", direction=firestore.Query.DESCENDING)
            .limit(limit * OPEN_SCAN)
            .stream(timeout=TIMEOUT_SECONDS)
        )
        tickets = [from_record(s.to_dict() or {}) for s in snapshots]
        return [t for t in tickets if t.status == "open"][:limit]


def firestore_handoff_queue(project_id: str) -> FirestoreHandoffQueue:
    """The queue in this project's `(default)` database, as the runtime account."""
    if not project_id:
        raise ValueError("Set GOOGLE_CLOUD_PROJECT for the Firestore handoff queue")
    return FirestoreHandoffQueue(firestore.Client(project=project_id, database="(default)"))

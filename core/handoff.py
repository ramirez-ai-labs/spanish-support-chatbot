"""Human handoff: when to offer a person, and the staff queue a customer joins (ADR 0008).

No model call decides it. The triggers are cheap and deterministic, checked on every message:

1. the customer asks for a person («agente», «persona», «humano», «asesor»)
2. a repeated question: the query vector retrieval already computed has cosine >= 0.95 with one of
   the last 3 questions
3. frustration: two matches in a conversation from a short Spanish list («ya te dije», «no sirve»,
   «no me entiendes»), or a message mostly in capitals or ending in «!!!»
4. low confidence: retrieval finds nothing above the threshold twice in a conversation
5. the per-conversation input-token cap; past it, the model isn't called again

An answer that triggers one ends with a `Handoff` event offering a person. Accepting is a button:
only a signed-in customer gets a ticket, since it needs an owner to reply to, and only in a
conversation where a person was offered. The ticket holds the redacted transcript and the reason
code, never anything the redaction didn't see. Staff read the queue with the `staff` claim, which a
script sets (infra/scripts/set-staff.sh), never the customer.

Thresholds and word lists are config here; M4's eval set calibrates them.
"""

import asyncio
import logging
import math
import re
import secrets
import time
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from core.identity import Caller, Tier
from core.sessions import Session, Sessions, Turn

if TYPE_CHECKING:  # core.ports imports core.sessions, which this module imports
    from core.ports import HandoffQueue

logger = logging.getLogger(__name__)

Reason = Literal[
    "asked_for_person",
    "repeated_question",
    "frustration",
    "low_confidence",
    "token_cap",
    "agent_limit",
]

TOKEN_CAP_REPLY = (
    "Esta conversación ya es muy larga para seguir aquí. ¿Quieres que te comunique con una persona?"
)


@dataclass(frozen=True)
class HandoffRules:
    ask_words: tuple[str, ...] = (
        "agente",
        "persona",
        "humano",
        "asesor",
        "asesora",
        "ejecutivo",
        "ejecutiva",
        "representante",
        "operador",
        "operadora",
    )
    frustration_phrases: tuple[str, ...] = (
        "ya te dije",
        "ya lo dije",
        "no sirve",
        "no sirves",
        "no me entiendes",
        "no entiendes",
        "no me ayudas",
        "no me estas ayudando",
        "otra vez lo mismo",
        "eso no es lo que",
        "que mal servicio",
        "pesimo",
    )
    repeat_cosine: float = 0.95
    recent_questions: int = 3
    frustration_hits: int = 2
    low_confidence_hits: int = 2
    conversation_input_tokens: int = 150_000  # about 15 card answers' worth; M5 sets budgets


DEFAULT_RULES = HandoffRules()

_PLACEHOLDER = re.compile(r"<[A-Z_]+_\d+>")


def fold(text: str) -> str:
    """Lowercase, without accents or placeholders, so «Ya te DIJE» and «ya te dije» match, and a
    `<PERSON_1>` is never read as words."""
    text = _PLACEHOLDER.sub(" ", text)
    decomposed = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def asks_for_person(text: str, rules: HandoffRules = DEFAULT_RULES) -> bool:
    words = set(re.findall(r"[a-zñ]+", fold(text)))
    return any(word in words or f"{word}s" in words for word in rules.ask_words)


def sounds_frustrated(text: str, rules: HandoffRules = DEFAULT_RULES) -> bool:
    folded = fold(text)
    if any(phrase in folded for phrase in rules.frustration_phrases):
        return True
    if text.rstrip().endswith("!!!"):
        return True
    letters = [c for c in _PLACEHOLDER.sub("", text) if c.isalpha()]
    return len(letters) >= 8 and sum(c.isupper() for c in letters) >= 0.7 * len(letters)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norms = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norms if norms else 0.0


@dataclass(frozen=True)
class Handoff:
    """The last event of an answer that offers a person, before `done`. `reason` is a code."""

    reason: Reason


def assess(
    session: Session | None,
    message: str,
    vector: Sequence[float] | None,
    found_sources: bool | None,
    rules: HandoffRules = DEFAULT_RULES,
) -> Reason | None:
    """The message's handoff trigger, if any, before the answer. Updates the session's counters
    and recent question vectors, which are saved with the turn.

    `found_sources` is None when there was no retrieval. Without a session, only a message asking
    for a person counts: the other triggers need the conversation.
    """
    asked = asks_for_person(message, rules)
    if session is None:
        return "asked_for_person" if asked else None
    reason: Reason | None = "asked_for_person" if asked else None
    if vector is not None:
        recent = session.question_vectors[-rules.recent_questions :]
        if reason is None and any(cosine(vector, v) >= rules.repeat_cosine for v in recent):
            reason = "repeated_question"
        # Rounded: 4 decimals keep the cosine to about 1e-4, at a third of the size.
        kept = [round(x, 4) for x in vector]
        session.question_vectors = [*recent, kept][-rules.recent_questions :]
    if sounds_frustrated(message, rules):
        session.signals["frustration"] = session.signals.get("frustration", 0) + 1
        if reason is None and session.signals["frustration"] >= rules.frustration_hits:
            reason = "frustration"
    if found_sources is False:
        session.signals["low_confidence"] = session.signals.get("low_confidence", 0) + 1
        if reason is None and session.signals["low_confidence"] >= rules.low_confidence_hits:
            reason = "low_confidence"
    return reason


def over_token_cap(session: Session | None, rules: HandoffRules = DEFAULT_RULES) -> bool:
    """True once the conversation has used its input tokens: the model isn't called again."""
    return session is not None and session.signals.get("input_tokens", 0) >= (
        rules.conversation_input_tokens
    )


def count_tokens(session: Session | None, input_tokens: int) -> None:
    if session is not None:
        session.signals["input_tokens"] = session.signals.get("input_tokens", 0) + input_tokens


# --- the staff queue ------------------------------------------------------------------------------


@dataclass(frozen=True)
class HandoffTicket:
    """A customer waiting for a person: the redacted transcript and why, never raw text."""

    id: str  # 128 random bits: the queue's key
    reference: str  # what the customer is shown, such as H-7F3A09C2
    sub: str
    market: str | None
    reason: str
    created_at: float
    transcript: list[Turn] = field(default_factory=list)
    status: str = "open"


class HandoffRefused(Exception):
    """`reason` is a code, safe to log and to show."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Handoffs:
    def __init__(
        self, queue: "HandoffQueue", sessions: Sessions, clock: Callable[[], float] = time.time
    ) -> None:
        self._queue = queue
        self._sessions = sessions
        self._clock = clock

    async def request(self, caller: Caller, session_id: str) -> str:
        """The customer accepted a person: a ticket in the staff queue, and its reference.

        Only in the caller's own conversation, and only where a person was offered. Asking again
        returns the same reference. Raises HandoffRefused.
        """
        if caller.sub is None or caller.tier is Tier.ANONYMOUS:
            raise HandoffRefused("sign_in_required")
        try:
            session = await asyncio.to_thread(self._sessions.find, caller, session_id)
        except Exception as exc:
            logger.warning("handoff_session_error type=%s", type(exc.__cause__ or exc).__name__)
            raise HandoffRefused("handoff_unavailable") from None
        if session is None:
            raise HandoffRefused("handoff_not_offered")
        if session.handoff_reference is not None:
            return session.handoff_reference
        if session.handoff_offered is None:
            raise HandoffRefused("handoff_not_offered")
        ticket = HandoffTicket(
            id=secrets.token_hex(16),
            reference=f"H-{secrets.token_hex(4).upper()}",
            sub=caller.sub,
            market=session.market,
            reason=session.handoff_offered,
            created_at=self._clock(),
            transcript=list(session.turns),
        )
        try:
            await asyncio.to_thread(self._queue.put, ticket)
        except Exception as exc:
            logger.warning("handoff_queue_error type=%s", type(exc.__cause__ or exc).__name__)
            raise HandoffRefused("handoff_unavailable") from None
        logger.info("handoff_requested reason=%s", ticket.reason)
        session.handoff_reference, session.handoff_offered = ticket.reference, None
        try:
            await asyncio.to_thread(self._sessions.save, session)
        except Exception as exc:  # the ticket is queued: a lost save only allows a duplicate
            logger.info("handoff_session_not_saved type=%s", type(exc).__name__)
        return ticket.reference

    async def queue(self, caller: Caller, limit: int = 50) -> list[HandoffTicket]:
        """The open tickets, newest first, for staff only. Raises HandoffRefused."""
        if caller.sub is None or not caller.staff:
            raise HandoffRefused("staff_only")
        try:
            tickets = await asyncio.to_thread(self._queue.open_tickets, limit)
        except Exception as exc:
            logger.warning("handoff_queue_error type=%s", type(exc.__cause__ or exc).__name__)
            raise HandoffRefused("handoff_unavailable") from None
        logger.info("handoff_queue_read count=%d", len(tickets))
        return tickets

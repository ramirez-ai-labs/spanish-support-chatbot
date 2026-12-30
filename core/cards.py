"""The customer's cards: the `check_card_status` tool and the `block_card` action (ADR 0008).

Cards are synthetic and stored by their last 4 digits only (migration 0005), so a full number
can't reach the model or the page. Ownership is the caller's verified `sub`: the store returns only
that owner's cards, so another customer's card is simply not found, and nothing says it exists.

`block_card` is an action: the model's call becomes a proposal the customer confirms with a button
after step-up (`core.actions`). It's checked twice: when proposed, against the cards
`check_card_status` already shows this caller, and when it runs, by the database function, which
only ever changes the caller's own card (migration 0006).
"""

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

from core.identity import Caller
from core.tools import Proposal, ToolDenied, ToolError, ToolSpec

if TYPE_CHECKING:  # core.ports imports core.tools; this module only needs the type
    from core.ports import CardStore


@dataclass(frozen=True)
class Card:
    last4: str
    kind: str  # "debit" or "credit"
    status: str  # "active" or "blocked"
    expires_on: date  # the last day it can be used
    market: str


CHECK_CARD_STATUS = ToolSpec(
    name="check_card_status",
    # Shown to the model: a fixed string, never customer data.
    description=(
        "Consulta el estado de las tarjetas del cliente que ha iniciado sesión: si están activas "
        "o bloqueadas, y si están vencidas. Úsala cuando el cliente pregunte por una de sus "
        "tarjetas. Con last4, solo esa tarjeta; sin last4, todas las suyas."
    ),
    parameters={
        "type": "object",
        "properties": {
            "last4": {
                "type": "string",
                "description": "Los últimos 4 dígitos de la tarjeta, si el cliente los dio.",
            }
        },
    },
)

BLOCK_CARD = ToolSpec(
    name="block_card",
    # Shown to the model: a fixed string, never customer data.
    description=(
        "Propone bloquear una tarjeta del cliente que ha iniciado sesión, por ejemplo si la perdió "
        "o se la robaron. No la bloquea: el cliente lo confirma con un botón y puede que tenga que "
        "iniciar sesión de nuevo. Necesita los últimos 4 dígitos de la tarjeta; si el cliente no "
        "los dio, consulta antes sus tarjetas o pregúntale cuál es. Nunca digas que ya está "
        "bloqueada."
    ),
    parameters={
        "type": "object",
        "properties": {
            "last4": {
                "type": "string",
                "description": "Los últimos 4 dígitos de la tarjeta que se va a bloquear.",
            }
        },
        "required": ["last4"],
    },
    action=True,
)

LAST4 = re.compile(r"[0-9]{4}")
KIND_ES = {"debit": "débito", "credit": "crédito"}


def masked(card: Card, today: date) -> dict[str, Any]:
    """What the model may see of a card: never more than its last 4 digits."""
    return {
        "kind": card.kind,
        "ending": card.last4,
        "status": card.status,
        "expired": card.expires_on < today,
        "expires": card.expires_on.strftime("%m/%Y"),
    }


def check_card_status(
    store: "CardStore", today: Callable[[], date] = date.today
) -> Callable[[Caller, Mapping[str, Any]], Awaitable[Mapping[str, Any]]]:
    """The tool's handler, reading `store` for the caller's own cards only."""

    async def handler(caller: Caller, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        if caller.sub is None:  # check_allowed already refuses anonymous callers
            raise ToolDenied("sign_in_required")
        last4 = arguments.get("last4")
        if last4 is not None and not (isinstance(last4, str) and LAST4.fullmatch(last4)):
            return {"error": "invalid_last4"}  # the model's argument, not trusted
        cards = await asyncio.to_thread(store.cards_of, caller.sub)  # the store call blocks
        if last4 is not None:
            cards = [card for card in cards if card.last4 == last4]
            if not cards:
                return {"error": "card_not_found"}
        now = today()
        return {"cards": [masked(card, now) for card in cards]}

    return handler


def _last4(arguments: Mapping[str, Any]) -> str:
    last4 = arguments.get("last4")
    if not (isinstance(last4, str) and LAST4.fullmatch(last4)):
        raise ToolError("invalid_last4")  # the model's argument, not trusted
    return last4


class BlockCard:
    """`block_card`'s proposal and its message; the handler below runs it."""

    spec = BLOCK_CARD

    def __init__(self, store: "CardStore") -> None:
        self._store = store

    async def propose(
        self, caller: Caller, arguments: Mapping[str, Any], market: str | None
    ) -> Proposal:
        if caller.sub is None:
            raise ToolDenied("sign_in_required")
        last4 = _last4(arguments)
        cards = await asyncio.to_thread(self._store.cards_of, caller.sub)
        card = next((card for card in cards if card.last4 == last4), None)
        if card is None:
            raise ToolError("card_not_found")  # another customer's card looks the same
        if card.status == "blocked":
            raise ToolError("card_already_blocked")
        kind = KIND_ES.get(card.kind, "")
        return Proposal(
            summary=(
                f"¿Bloquear tu tarjeta de {kind} terminada en {last4}? Dejará de funcionar de "
                "inmediato y no podrás desbloquearla desde aquí."
            ),
            arguments={"last4": last4},
            target=f"*{last4}",
        )

    def done_message(self, result: Mapping[str, Any]) -> str:
        last4 = result.get("ending", "")
        if result.get("already_blocked"):
            return f"Tu tarjeta terminada en {last4} ya estaba bloqueada."
        return (
            f"Listo: bloqueé tu tarjeta terminada en {last4}. Si necesitas una nueva, puedo abrir "
            "un ticket de soporte."
        )


def block_card(
    store: "CardStore",
) -> Callable[[Caller, Mapping[str, Any]], Awaitable[Mapping[str, Any]]]:
    """The action's handler. Runs only confirmed and with step-up (`check_allowed`)."""

    async def handler(caller: Caller, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        if caller.sub is None:
            raise ToolDenied("sign_in_required")
        last4 = _last4(arguments)
        outcome = await asyncio.to_thread(store.block, caller.sub, last4)
        if outcome == "not_found":
            return {"error": "card_not_found"}
        return {"ending": last4, "status": "blocked", "already_blocked": outcome != "blocked"}

    return handler

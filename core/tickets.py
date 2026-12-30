"""The `open_ticket` action: a support ticket a person picks up (ADR 0008).

A ticket has only a topic from a fixed list, its owner and its market: no free text, so nothing
the model writes is stored, and a fooled model can't put words in a customer's ticket. The market
is the conversation's, set by the server when the action is proposed, never by the model. The
customer confirms it with a button after step-up, like every action (`core.actions`).
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from core.identity import Caller
from core.tools import Proposal, ToolDenied, ToolError, ToolSpec

if TYPE_CHECKING:  # core.ports imports core.tools; this module only needs the type
    from core.ports import TicketStore

# The topics migration 0006 accepts, as the customer reads them.
TOPICS = {
    "card": "tus tarjetas",
    "account": "tu cuenta",
    "payment": "un pago",
    "fraud": "un posible fraude",
    "other": "otro tema",
}

OPEN_TICKET = ToolSpec(
    name="open_ticket",
    # Shown to the model: a fixed string, never customer data.
    description=(
        "Propone abrir un ticket de soporte para que una persona del banco revise el caso del "
        "cliente que ha iniciado sesión, cuando tú no puedes resolverlo, por ejemplo para pedir "
        "una tarjeta nueva o revisar un cargo. No lo abre: el cliente lo confirma con un botón y "
        "puede que tenga que iniciar sesión de nuevo. Nunca digas que ya está abierto."
    ),
    parameters={
        "type": "object",
        "properties": {
            "topic": {
                "type": "string",
                "enum": list(TOPICS),
                "description": "El tema del caso: card, account, payment, fraud u other.",
            }
        },
        "required": ["topic"],
    },
    action=True,
)


def _topic(arguments: Mapping[str, Any]) -> str:
    topic = arguments.get("topic")
    if not (isinstance(topic, str) and topic in TOPICS):
        raise ToolError("invalid_topic")  # the model's argument, not trusted
    return topic


class OpenTicket:
    """`open_ticket`'s proposal and its message; the handler below runs it."""

    spec = OPEN_TICKET

    async def propose(
        self, caller: Caller, arguments: Mapping[str, Any], market: str | None
    ) -> Proposal:
        if caller.sub is None:
            raise ToolDenied("sign_in_required")
        topic = _topic(arguments)
        if market is None:
            raise ToolError("market_required")
        return Proposal(
            summary=(
                f"¿Abrir un ticket de soporte sobre {TOPICS[topic]}? Una persona del banco lo "
                "revisará y te responderá."
            ),
            arguments={"topic": topic, "market": market},
            target=topic,
        )

    def done_message(self, result: Mapping[str, Any]) -> str:
        reference = result.get("reference", "")
        return (
            f"Listo: abrí el ticket {reference}. Una persona del banco lo revisará y te responderá."
        )


def open_ticket(
    store: "TicketStore",
) -> Callable[[Caller, Mapping[str, Any]], Awaitable[Mapping[str, Any]]]:
    """The action's handler. Runs only confirmed and with step-up (`check_allowed`)."""

    async def handler(caller: Caller, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
        if caller.sub is None:
            raise ToolDenied("sign_in_required")
        topic = _topic(arguments)
        market = arguments.get("market")
        if not (isinstance(market, str) and market):
            raise ToolError("market_required")
        reference = await asyncio.to_thread(store.open, caller.sub, market, topic)
        return {"reference": reference, "topic": topic}

    return handler

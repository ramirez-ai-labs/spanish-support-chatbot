"""Action tools (ADR 0008): the model proposes, the customer's button decides, and all is audited.

Runs the chat's agent loop with the mock LLM scripted to ask for an action, then `Actions.decide` as
the API's button does, on in-memory stores. Synthetic cards and subs only.
"""

import asyncio
import dataclasses
from collections.abc import Sequence
from datetime import date
from typing import Any

import pytest

from adapters.shared.in_process_tools import InProcessToolProvider, Tool
from adapters.shared.memory_audit import MemoryAuditLog
from adapters.shared.memory_cards import MemoryCardStore
from adapters.shared.memory_sessions import MemorySessionStore
from adapters.shared.memory_tickets import MemoryTicketStore
from adapters.shared.mock_llm import MockLLM
from core.actions import (
    DECLINED_REPLY,
    MAX_PENDING,
    PENDING_SECONDS,
    ActionRefused,
    Actions,
    Decided,
    arguments_sha256,
)
from core.cards import BLOCK_CARD, CHECK_CARD_STATUS, BlockCard, Card, block_card, check_card_status
from core.chat import ChatService, Confirm
from core.identity import ANONYMOUS, Caller, Tier
from core.redaction import unredacted
from core.sessions import Session, Sessions
from core.tickets import OPEN_TICKET, OpenTicket, open_ticket
from core.tools import ToolCall

KEY = bytes.fromhex("cd" * 32)  # synthetic
NOW = 1_800_000_000.0
ALICE_SUB, BOB_SUB = "test-sub-alice", "test-sub-bob"
ALICE = Caller(Tier.SIGNED_IN, ALICE_SUB, auth_time=int(NOW) - 3600)
ALICE_STEP_UP = Caller(Tier.STEP_UP, ALICE_SUB, auth_time=int(NOW) - 30)
BOB_STEP_UP = Caller(Tier.STEP_UP, BOB_SUB, auth_time=int(NOW) - 30)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


@dataclasses.dataclass
class World:
    clock: Clock
    cards: MemoryCardStore
    tickets: MemoryTicketStore
    audit: MemoryAuditLog
    sessions: Sessions
    actions: Actions
    tools: InProcessToolProvider

    def status(self, sub: str, last4: str) -> str:
        return next(c.status for c in self.cards.cards_of(sub) if c.last4 == last4)

    def decisions(self) -> list[str]:
        return [record.decision for record in self.audit.records]

    def chat(
        self, calls: Sequence[ToolCall], caller: Caller = ALICE, session: Session | None = None
    ) -> tuple[list[Any], Session]:
        """One message whose model asks for `calls`, in a session (a new one if none)."""
        if session is None:
            session = self.sessions.start(caller, "US")
        llm = MockLLM(reply="Entendido.", tool_steps=[calls])
        service = ChatService(llm, sessions=self.sessions, tools=self.tools, actions=self.actions)

        async def consume() -> list[Any]:
            return [
                e
                async for e in service.reply(unredacted("Perdí mi tarjeta."), None, session, caller)
            ]

        events = asyncio.run(consume())
        self.last_llm = llm
        return events, session

    def decide(
        self, caller: Caller, session: Session, action_id: str, confirm: bool = True
    ) -> Decided:
        return asyncio.run(self.actions.decide(caller, session.id, action_id, confirm, None))


@pytest.fixture
def world() -> World:
    clock = Clock()
    cards = MemoryCardStore(
        [
            (ALICE_SUB, Card("4417", "debit", "active", date(2030, 1, 31), "US")),
            (ALICE_SUB, Card("0280", "credit", "blocked", date(2030, 1, 31), "US")),
            (BOB_SUB, Card("9999", "debit", "active", date(2030, 1, 31), "US")),
        ]
    )
    tickets = MemoryTicketStore()
    audit = MemoryAuditLog()
    sessions = Sessions(MemorySessionStore(), KEY, clock=clock)
    tools = InProcessToolProvider(
        [
            Tool(CHECK_CARD_STATUS, check_card_status(cards)),
            Tool(BLOCK_CARD, block_card(cards)),
            Tool(OPEN_TICKET, open_ticket(tickets)),
        ]
    )
    actions = Actions([BlockCard(cards), OpenTicket()], tools, audit, sessions, clock=clock)
    return World(clock, cards, tickets, audit, sessions, actions, tools)


BLOCK_4417 = [ToolCall("block_card", {"last4": "4417"})]


def confirm_event(events: list[Any]) -> Confirm:
    (confirm,) = [e for e in events if isinstance(e, Confirm)]
    return confirm


# --- proposing ------------------------------------------------------------------------------------


def test_an_action_the_model_asks_for_is_proposed_and_nothing_runs(world: World) -> None:
    events, session = world.chat(BLOCK_4417)

    confirm = confirm_event(events)
    assert events[-1] == confirm  # the answer ends with the button
    text = "".join(e for e in events if isinstance(e, str))
    assert text.endswith(confirm.summary)
    assert "terminada en 4417" in confirm.summary and confirm.summary.startswith("¿Bloquear")
    assert world.status(ALICE_SUB, "4417") == "active"
    assert world.decisions() == ["proposed"]
    assert len(world.last_llm.last_steps) == 0  # one model call: no result went back


def test_the_proposal_waits_in_the_saved_session(world: World) -> None:
    events, session = world.chat(BLOCK_4417)

    stored = world.sessions.find(ALICE, session.id)
    assert stored is not None
    (pending,) = stored.pending
    assert pending.id == confirm_event(events).action_id
    assert (pending.tool, pending.arguments, pending.target) == (
        "block_card",
        {"last4": "4417"},
        "*4417",
    )
    assert pending.expires_at == NOW + PENDING_SECONDS
    assert stored.turns[-1].answer.endswith(pending.summary)  # the model will know it was asked


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        ({"last4": "9999"}, "card_not_found"),  # Bob's card: looks like no card at all
        ({"last4": "0280"}, "card_already_blocked"),
        ({"last4": "44"}, "invalid_last4"),
        ({}, "invalid_last4"),
    ],
)
def test_a_proposal_that_fails_its_checks_offers_nothing_and_tells_the_model(
    world: World, arguments: dict[str, str], reason: str
) -> None:
    events, session = world.chat([ToolCall("block_card", arguments)])

    assert not any(isinstance(e, Confirm) for e in events)
    (step,) = world.last_llm.last_steps
    assert step.results == ({"error": reason},)
    assert session.pending == []
    assert world.audit.records == []
    assert world.status(BOB_SUB, "9999") == "active"


def test_a_proposal_that_cannot_be_audited_is_not_offered(world: World) -> None:
    world.audit.fail = True

    events, session = world.chat(BLOCK_4417)

    assert not any(isinstance(e, Confirm) for e in events)
    assert world.last_llm.last_steps[0].results == ({"error": "action_unavailable"},)
    assert session.pending == []


def test_without_a_session_to_keep_it_nothing_is_proposed(world: World) -> None:
    service = ChatService(
        MockLLM(tool_steps=[BLOCK_4417]), tools=world.tools, actions=world.actions
    )

    async def consume() -> list[Any]:
        return [e async for e in service.reply(unredacted("Bloquéala"), None, None, ALICE)]

    events = asyncio.run(consume())

    assert not any(isinstance(e, Confirm) for e in events)
    assert world.audit.records == []


def test_one_proposal_per_answer_and_other_calls_in_the_round_do_not_run(world: World) -> None:
    calls = [
        ToolCall("check_card_status", {}),
        ToolCall("block_card", {"last4": "4417"}),
        ToolCall("open_ticket", {"topic": "card"}),
    ]

    events, session = world.chat(calls)

    assert confirm_event(events)
    assert [p.tool for p in session.pending] == ["block_card"]
    assert world.decisions() == ["proposed"]


def test_a_session_keeps_only_the_latest_proposals(world: World) -> None:
    _, session = world.chat(BLOCK_4417)
    for _ in range(MAX_PENDING + 1):
        stored = world.sessions.find(ALICE, session.id)
        assert stored is not None
        _, session = world.chat(BLOCK_4417, session=stored)

    assert len(session.pending) == MAX_PENDING


# --- deciding -------------------------------------------------------------------------------------


def test_confirming_without_step_up_is_refused_and_the_action_waits(world: World) -> None:
    events, session = world.chat(BLOCK_4417)
    action_id = confirm_event(events).action_id

    with pytest.raises(ActionRefused) as refused:
        world.decide(ALICE, session, action_id)

    assert refused.value.reason == "step_up_required"
    assert world.status(ALICE_SUB, "4417") == "active"
    assert world.decisions() == ["proposed", "denied"]
    assert world.audit.records[-1].reason == "step_up_required"
    # Signed in again: the same button works.
    decided = world.decide(ALICE_STEP_UP, session, action_id)
    assert decided.status == "executed"


def test_confirming_with_step_up_runs_it_and_records_each_step(world: World) -> None:
    events, session = world.chat(BLOCK_4417)

    decided = world.decide(ALICE_STEP_UP, session, confirm_event(events).action_id)

    assert decided == Decided(
        "executed",
        "Listo: bloqueé tu tarjeta terminada en 4417. Si necesitas una nueva, puedo abrir un "
        "ticket de soporte.",
    )
    assert world.status(ALICE_SUB, "4417") == "blocked"
    assert world.decisions() == ["proposed", "confirmed", "executed"]
    confirmed = world.audit.records[1]
    assert (confirmed.actor_sub, confirmed.actor_tier, confirmed.auth_time) == (
        ALICE_SUB,
        "step_up",
        ALICE_STEP_UP.auth_time,
    )
    assert confirmed.target == "*4417"
    assert confirmed.arguments_sha256 == arguments_sha256({"last4": "4417"})


def test_the_decision_becomes_a_turn_so_the_model_knows(world: World) -> None:
    events, session = world.chat(BLOCK_4417)
    world.decide(ALICE_STEP_UP, session, confirm_event(events).action_id)

    stored = world.sessions.find(ALICE, session.id)
    assert stored is not None
    assert stored.pending == []
    assert stored.turns[-1].question == "Confirmo."
    assert stored.turns[-1].answer.startswith("Listo: bloqueé")


def test_a_confirmation_works_once(world: World) -> None:
    events, session = world.chat(BLOCK_4417)
    action_id = confirm_event(events).action_id
    world.decide(ALICE_STEP_UP, session, action_id)

    with pytest.raises(ActionRefused) as again:
        world.decide(ALICE_STEP_UP, session, action_id)

    assert again.value.reason == "action_not_found"
    assert world.decisions() == ["proposed", "confirmed", "executed"]


def test_a_confirmation_racing_with_another_loses_and_runs_nothing(world: World) -> None:
    events, session = world.chat(BLOCK_4417)
    action_id = confirm_event(events).action_id
    stale = world.sessions.find(ALICE, session.id)  # loaded before the first decision saves
    assert stale is not None

    class StaleSessions(Sessions):
        def find(self, caller: Caller, session_id: str) -> Session | None:
            return stale

    world.decide(ALICE_STEP_UP, session, action_id)
    racing = Actions(
        [BlockCard(world.cards), OpenTicket()],
        world.tools,
        world.audit,
        StaleSessions(world.sessions._store, KEY, clock=world.clock),
        clock=world.clock,
    )

    with pytest.raises(ActionRefused) as lost:
        asyncio.run(racing.decide(ALICE_STEP_UP, session.id, action_id, True, None))

    assert lost.value.reason == "action_not_found"
    assert world.decisions().count("executed") == 1


def test_an_expired_proposal_is_refused_and_recorded(world: World) -> None:
    events, session = world.chat(BLOCK_4417)
    world.clock.now += PENDING_SECONDS

    with pytest.raises(ActionRefused) as expired:
        world.decide(ALICE_STEP_UP, session, confirm_event(events).action_id)

    assert expired.value.reason == "action_expired"
    assert world.status(ALICE_SUB, "4417") == "active"
    assert world.decisions() == ["proposed", "expired"]


def test_declining_changes_nothing(world: World) -> None:
    events, session = world.chat(BLOCK_4417)

    decided = world.decide(ALICE, session, confirm_event(events).action_id, confirm=False)

    assert decided == Decided("declined", DECLINED_REPLY)
    assert world.status(ALICE_SUB, "4417") == "active"
    assert world.decisions() == ["proposed", "declined"]


@pytest.mark.parametrize("caller", [BOB_STEP_UP, ANONYMOUS])
def test_someone_elses_proposal_cannot_be_decided(world: World, caller: Caller) -> None:
    events, session = world.chat(BLOCK_4417)

    with pytest.raises(ActionRefused) as refused:
        world.decide(caller, session, confirm_event(events).action_id)

    assert refused.value.reason in ("action_not_found", "sign_in_required")
    assert world.status(ALICE_SUB, "4417") == "active"
    assert world.decisions() == ["proposed"]


def test_an_unknown_action_or_session_looks_the_same(world: World) -> None:
    _, session = world.chat(BLOCK_4417)

    for session_id, action_id in ((session.id, "f" * 32), ("e" * 32, "f" * 32), ("x", "y")):
        with pytest.raises(ActionRefused) as refused:
            asyncio.run(world.actions.decide(ALICE_STEP_UP, session_id, action_id, True, None))
        assert refused.value.reason == "action_not_found"


def test_an_action_whose_confirmation_cannot_be_audited_never_runs(world: World) -> None:
    events, session = world.chat(BLOCK_4417)
    world.audit.fail = True

    with pytest.raises(ActionRefused) as refused:
        world.decide(ALICE_STEP_UP, session, confirm_event(events).action_id)

    assert refused.value.reason == "audit_unavailable"
    assert world.status(ALICE_SUB, "4417") == "active"


def test_a_card_gone_since_the_proposal_fails_and_is_recorded(world: World) -> None:
    events, session = world.chat(BLOCK_4417)
    world.cards._cards = [(o, c) for o, c in world.cards._cards if c.last4 != "4417"]

    decided = world.decide(ALICE_STEP_UP, session, confirm_event(events).action_id)

    assert decided.status == "failed"
    assert world.decisions() == ["proposed", "confirmed", "failed"]
    assert world.audit.records[-1].reason == "card_not_found"


# --- open_ticket ----------------------------------------------------------------------------------


def test_a_ticket_is_opened_for_the_owner_in_the_conversations_market(world: World) -> None:
    # The model can't choose the market: the server takes the conversation's.
    calls = [ToolCall("open_ticket", {"topic": "card", "market": "ES"})]
    session = world.sessions.start(ALICE, "MX")

    events, session = world.chat(calls, session=session)
    confirm = confirm_event(events)
    assert confirm.summary.startswith("¿Abrir un ticket de soporte sobre tus tarjetas?")
    assert world.tickets.tickets == {}

    decided = world.decide(ALICE_STEP_UP, session, confirm.action_id)

    ((reference, owner),) = [(ref, t) for ref, t in world.tickets.tickets.items()]
    assert owner == (ALICE_SUB, "MX", "card")
    assert reference in decided.message
    assert world.audit.records[0].target == "card"


def test_a_ticket_topic_outside_the_list_is_refused(world: World) -> None:
    events, _ = world.chat([ToolCall("open_ticket", {"topic": "llámame"})])

    assert not any(isinstance(e, Confirm) for e in events)
    assert world.last_llm.last_steps[0].results == ({"error": "invalid_topic"},)

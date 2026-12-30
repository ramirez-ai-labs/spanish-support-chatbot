"""Human handoff (ADR 0008): deterministic triggers, the `Handoff` event, and the staff queue.

Synthetic messages and subs only.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient

from adapters.shared.memory_handoffs import MemoryHandoffQueue
from adapters.shared.memory_sessions import MemorySessionStore
from adapters.shared.mock_llm import MockLLM
from apps.api.main import build_handoff_queue, create_app
from core.chat import STEP_LIMIT_REPLY, ChatService
from core.handoff import (
    TOKEN_CAP_REPLY,
    Handoff,
    HandoffRefused,
    HandoffRules,
    Handoffs,
    asks_for_person,
    assess,
    cosine,
    sounds_frustrated,
)
from core.identity import (
    ANONYMOUS,
    STEP_UP_WINDOW_SECONDS,
    Caller,
    InvalidToken,
    Tier,
    VerifiedToken,
)
from core.redaction import unredacted
from core.sessions import Session, Sessions
from core.tools import ToolCall, ToolRequest, ToolSpec, ToolStep
from core.usage import TokenUsage
from tests.unit.test_sessions_api import parse_sse
from tests.unit.test_sign_in_api import FakeBotCheck

KEY = bytes.fromhex("12" * 32)  # synthetic
ALICE = Caller(Tier.SIGNED_IN, "test-sub-alice", auth_time=int(time.time()) - 3600)
STAFF = Caller(Tier.SIGNED_IN, "test-sub-staff", auth_time=int(time.time()) - 3600, staff=True)


# --- the triggers ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "Quiero hablar con un agente",
        "¿Me pasas con una PERSONA real?",
        "necesito un asesor humano",
        "Comunícame con un representante, por favor",
    ],
)
def test_asking_for_a_person_is_recognized(message: str) -> None:
    assert asks_for_person(message)


@pytest.mark.parametrize(
    "message",
    [
        "¿Cómo bloqueo mi tarjeta?",
        "Mi nombre es <PERSON_1>",  # a placeholder is never read as words
        "Quiero una cuenta personal",
    ],
)
def test_other_messages_do_not_ask_for_a_person(message: str) -> None:
    assert not asks_for_person(message)


@pytest.mark.parametrize(
    "message",
    [
        "Ya te dije que no",
        "esto NO SIRVE",
        "¡¡no me entiendes!!",
        "¿Dónde está mi dinero!!!",
        "NO PUEDO ENTRAR A MI CUENTA",
    ],
)
def test_frustration_is_recognized(message: str) -> None:
    assert sounds_frustrated(message)


@pytest.mark.parametrize("message", ["Gracias", "¿Cuánto cuesta un retiro en el ATM?", "OK"])
def test_calm_messages_are_not_frustrated(message: str) -> None:
    assert not sounds_frustrated(message)


def test_cosine() -> None:
    assert cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert cosine([1.0], [1.0, 0.0]) == 0.0
    assert cosine([], []) == 0.0


def new_session() -> Session:
    return Sessions(MemorySessionStore(), KEY).start(ALICE, "MX")


def test_a_repeated_question_triggers_on_its_second_time() -> None:
    session = new_session()
    assert assess(session, "¿Cómo bloqueo mi tarjeta?", [1.0, 0.0], True) is None
    assert assess(session, "¿Y cómo la bloqueo?", [0.99, 0.05], True) == "repeated_question"


def test_only_the_last_three_questions_count_and_are_kept() -> None:
    session = new_session()
    assess(session, "uno", [1.0, 0.0], True)
    for vector in ([0.0, 1.0], [-1.0, 0.0], [0.0, -1.0]):
        assess(session, "otro", vector, True)

    assert len(session.question_vectors) == 3
    assert assess(session, "uno otra vez", [1.0, 0.0], True) is None


def test_frustration_triggers_on_the_second_match() -> None:
    session = new_session()
    assert assess(session, "no sirve", None, True) is None
    assert assess(session, "ya te dije", None, True) == "frustration"


def test_low_confidence_triggers_on_the_second_answer_without_sources() -> None:
    session = new_session()
    assert assess(session, "¿Venden seguros de mascotas?", None, False) is None
    assert assess(session, "¿Y de autos clásicos?", None, False) == "low_confidence"
    assert assess(new_session(), "Hola", None, None) is None  # no retrieval: nothing to judge


def test_without_a_session_only_asking_for_a_person_counts() -> None:
    assert assess(None, "quiero un agente", [1.0], False) == "asked_for_person"
    assert assess(None, "no sirve!!!", [1.0], False) is None


# --- in the chat ----------------------------------------------------------------------------------


def chat_events(
    service: ChatService, message: str, session: Session | None, caller: Caller = ALICE
) -> list[Any]:
    async def consume() -> list[Any]:
        return [e async for e in service.reply(unredacted(message), None, session, caller)]

    return asyncio.run(consume())


def test_an_answer_that_offers_a_person_ends_with_a_handoff_event() -> None:
    sessions = Sessions(MemorySessionStore(), KEY)
    service = ChatService(MockLLM(reply="Claro."), sessions=sessions, handoff=HandoffRules())
    session = sessions.start(ALICE, "MX")

    events = chat_events(service, "Quiero hablar con un agente", session)

    assert events[-1] == Handoff("asked_for_person")
    assert "".join(e for e in events if isinstance(e, str)).strip() == "Claro."
    stored = sessions.find(ALICE, session.id)
    assert stored is not None and stored.handoff_offered == "asked_for_person"


def test_without_handoff_rules_nothing_is_offered() -> None:
    events = chat_events(ChatService(MockLLM()), "Quiero hablar con un agente", None)

    assert not any(isinstance(e, Handoff) for e in events)


def test_past_the_token_cap_the_model_is_not_called_and_a_person_is_offered() -> None:
    class CountingLLM(MockLLM):
        calls = 0

        async def stream(self, *args: Any, **kwargs: Any) -> AsyncIterator[str | ToolRequest]:
            type(self).calls += 1
            async for item in super().stream(*args, **kwargs):
                yield item

    rules = HandoffRules(conversation_input_tokens=50)
    sessions = Sessions(MemorySessionStore(), KEY)
    service = ChatService(CountingLLM(), sessions=sessions, handoff=rules)
    session = sessions.start(ALICE, "MX")

    first = chat_events(service, "¿Cómo bloqueo mi tarjeta?", session)  # the mock counts ~80
    assert first[-1] == Handoff("token_cap")
    stored = sessions.find(ALICE, session.id)
    assert stored is not None
    second = chat_events(service, "¿Y si la encuentro?", stored)

    assert CountingLLM.calls == 1
    assert second == [TOKEN_CAP_REPLY, Handoff("token_cap")]


def test_the_agent_step_limit_offers_a_person() -> None:
    class LoopingLLM:
        model = "looping"

        async def stream(
            self,
            system: str,
            user_message: str,
            usage: TokenUsage | None = None,
            history: Sequence[Any] = (),
            tools: Sequence[ToolSpec] = (),
            steps: Sequence[ToolStep] = (),
        ) -> AsyncIterator[str | ToolRequest]:
            yield ToolRequest((ToolCall("check_card_status", {}),), object())

    from tests.unit.test_agent import card_tools

    sessions = Sessions(MemorySessionStore(), KEY)
    service = ChatService(
        LoopingLLM(), sessions=sessions, tools=card_tools(), handoff=HandoffRules()
    )

    events = chat_events(service, "¿Mi tarjeta?", sessions.start(ALICE, "MX"))

    assert STEP_LIMIT_REPLY in "".join(e for e in events if isinstance(e, str))
    assert events[-1] == Handoff("agent_limit")


# --- the queue ------------------------------------------------------------------------------------


def offered(sessions: Sessions, caller: Caller = ALICE) -> Session:
    session = sessions.start(caller, "MX")
    session.add_turn(unredacted("Quiero un agente, soy <PERSON_1>"), "Claro.")
    session.handoff_offered = "asked_for_person"
    sessions.save(session)
    return session


def test_accepting_puts_the_redacted_transcript_in_the_queue() -> None:
    queue, sessions = MemoryHandoffQueue(), Sessions(MemorySessionStore(), KEY)
    handoffs = Handoffs(queue, sessions)
    session = offered(sessions)

    reference = asyncio.run(handoffs.request(ALICE, session.id))

    (ticket,) = queue.open_tickets(10)
    assert ticket.reference == reference and reference.startswith("H-")
    assert (ticket.sub, ticket.market, ticket.reason) == (ALICE.sub, "MX", "asked_for_person")
    assert ticket.transcript[0].question == "Quiero un agente, soy <PERSON_1>"


def test_accepting_twice_gives_the_same_ticket() -> None:
    queue, sessions = MemoryHandoffQueue(), Sessions(MemorySessionStore(), KEY)
    handoffs = Handoffs(queue, sessions)
    session = offered(sessions)

    first = asyncio.run(handoffs.request(ALICE, session.id))
    second = asyncio.run(handoffs.request(ALICE, session.id))

    assert first == second
    assert len(queue.open_tickets(10)) == 1


@pytest.mark.parametrize(
    ("caller", "reason"),
    [
        (ANONYMOUS, "sign_in_required"),
        (Caller(Tier.SIGNED_IN, "test-sub-bob", auth_time=0), "handoff_not_offered"),
    ],
)
def test_only_the_owner_of_an_offer_gets_a_ticket(caller: Caller, reason: str) -> None:
    queue, sessions = MemoryHandoffQueue(), Sessions(MemorySessionStore(), KEY)
    session = offered(sessions)

    with pytest.raises(HandoffRefused) as refused:
        asyncio.run(Handoffs(queue, sessions).request(caller, session.id))

    assert refused.value.reason == reason
    assert queue.open_tickets(10) == []


def test_no_ticket_where_no_person_was_offered() -> None:
    queue, sessions = MemoryHandoffQueue(), Sessions(MemorySessionStore(), KEY)
    session = sessions.start(ALICE, "MX")
    sessions.save(session)

    with pytest.raises(HandoffRefused) as refused:
        asyncio.run(Handoffs(queue, sessions).request(ALICE, session.id))

    assert refused.value.reason == "handoff_not_offered"


def test_only_staff_read_the_queue() -> None:
    queue, sessions = MemoryHandoffQueue(), Sessions(MemorySessionStore(), KEY)
    handoffs = Handoffs(queue, sessions)
    asyncio.run(handoffs.request(ALICE, offered(sessions).id))

    with pytest.raises(HandoffRefused) as refused:
        asyncio.run(handoffs.queue(ALICE))
    assert refused.value.reason == "staff_only"
    assert len(asyncio.run(handoffs.queue(STAFF))) == 1


# --- in the API -----------------------------------------------------------------------------------


class FakeIdentity:
    """`alice`, `bob` and `staff` tokens, signed in an hour ago."""

    def verify(self, token: str) -> VerifiedToken:
        if token not in ("alice", "bob", "staff"):
            raise InvalidToken("invalid")
        auth_time = int(time.time()) - STEP_UP_WINDOW_SECONDS - 3600
        return VerifiedToken(f"test-sub-{token}", auth_time, staff=token == "staff")


def api() -> TestClient:
    return TestClient(
        create_app(
            llm=MockLLM(reply="Claro, te comunico."),
            identity=FakeIdentity(),
            bot_check=FakeBotCheck(),
            sessions=Sessions(MemorySessionStore(), KEY),
            handoff_queue=MemoryHandoffQueue(),
        )
    )


def headers(token: str | None) -> dict[str, str]:
    base = {"CF-Turnstile-Response": "solved"}
    return {**base, "Authorization": f"Bearer {token}"} if token else base


def ask_for_a_person(client: TestClient, token: str | None = "alice") -> tuple[str, list[Any]]:
    response = client.post(
        "/v1/chat",
        json={"message": "Quiero hablar con un agente", "market": "MX"},
        headers=headers(token),
    )
    events = parse_sse(response.text)
    return next(d["session_id"] for n, d in events if n == "session"), events


def test_the_stream_offers_a_person_before_done() -> None:
    _, events = ask_for_a_person(api())

    assert [name for name, _ in events][-2:] == ["handoff", "done"]
    assert events[-2][1] == {"reason": "asked_for_person"}


def test_a_signed_in_customer_gets_a_ticket_and_staff_see_it() -> None:
    client = api()
    session_id, _ = ask_for_a_person(client)

    created = client.post("/v1/handoffs", json={"session_id": session_id}, headers=headers("alice"))
    assert created.status_code == 201
    reference = created.json()["reference"]

    queue = client.get("/v1/handoffs", headers={"Authorization": "Bearer staff"})
    assert queue.status_code == 200
    (ticket,) = queue.json()["handoffs"]
    assert (ticket["reference"], ticket["sub"], ticket["reason"]) == (
        reference,
        "test-sub-alice",
        "asked_for_person",
    )
    assert ticket["transcript"][0]["question"] == "Quiero hablar con un agente"


@pytest.mark.parametrize(
    ("token", "status", "error"),
    [
        (None, 401, "sign_in_required"),  # anonymous visitors are asked to sign in first
        ("bob", 409, "handoff_not_offered"),  # someone else's conversation: nothing was offered
    ],
)
def test_a_ticket_needs_the_owner_of_the_offer(token: str | None, status: int, error: str) -> None:
    client = api()
    session_id, _ = ask_for_a_person(client)

    response = client.post("/v1/handoffs", json={"session_id": session_id}, headers=headers(token))

    assert (response.status_code, response.json()) == (status, {"error": error})


def test_customers_cannot_read_the_queue() -> None:
    client = api()

    for auth, status in (({"Authorization": "Bearer alice"}, 403), ({}, 403)):
        assert client.get("/v1/handoffs", headers=auth).status_code == status


def test_handoff_queue_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HANDOFF_QUEUE", raising=False)
    assert build_handoff_queue() is None
    monkeypatch.setenv("HANDOFF_QUEUE", "memory")
    assert isinstance(build_handoff_queue(), MemoryHandoffQueue)
    monkeypatch.setenv("HANDOFF_QUEUE", "nope")
    with pytest.raises(ValueError, match="Unknown HANDOFF_QUEUE"):
        build_handoff_queue()


def test_a_handoff_queue_needs_sessions() -> None:
    with pytest.raises(RuntimeError, match="SESSION_STORE"):
        create_app(llm=MockLLM(), handoff_queue=MemoryHandoffQueue())

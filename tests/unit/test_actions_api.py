"""Action tools in the API (ADR 0008): `event: confirm` ends the answer; only the button runs it.

The identity provider is a fake that maps a test token to a synthetic caller, so step-up is just a
recent `auth_time`. Synthetic cards and subs only.
"""

import json
import time
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient

from adapters.shared.in_process_tools import InProcessToolProvider, Tool
from adapters.shared.memory_audit import MemoryAuditLog
from adapters.shared.memory_cards import MemoryCardStore
from adapters.shared.memory_sessions import MemorySessionStore
from adapters.shared.mock_llm import MockLLM
from apps.api.main import action_tools_on, build_audit_log, create_app
from core.cards import BLOCK_CARD, CHECK_CARD_STATUS, BlockCard, Card, block_card, check_card_status
from core.identity import STEP_UP_WINDOW_SECONDS, InvalidToken, VerifiedToken
from core.sessions import Sessions
from core.tools import ToolCall
from tests.unit.test_sessions_api import parse_sse
from tests.unit.test_sign_in_api import FakeBotCheck

KEY = bytes.fromhex("ef" * 32)  # synthetic
ALICE_SUB, BOB_SUB = "test-sub-alice", "test-sub-bob"


class FakeIdentity:
    """`<who>-<recent|old>` tokens: a recent one is within the step-up window."""

    def verify(self, token: str) -> VerifiedToken:
        who, _, age = token.partition("-")
        if who not in ("alice", "bob") or age not in ("recent", "old"):
            raise InvalidToken("invalid")
        ago = 30 if age == "recent" else STEP_UP_WINDOW_SECONDS + 600
        return VerifiedToken(f"test-sub-{who}", auth_time=int(time.time()) - ago)


class World:
    def __init__(self) -> None:
        self.cards = MemoryCardStore(
            [
                (ALICE_SUB, Card("4417", "debit", "active", date(2030, 1, 31), "US")),
                (BOB_SUB, Card("9999", "debit", "active", date(2030, 1, 31), "US")),
            ]
        )
        self.audit = MemoryAuditLog()
        self.llm = MockLLM(tool_steps=[[ToolCall("block_card", {"last4": "4417"})]])
        tools = InProcessToolProvider(
            [
                Tool(CHECK_CARD_STATUS, check_card_status(self.cards)),
                Tool(BLOCK_CARD, block_card(self.cards)),
            ]
        )
        app = create_app(
            llm=self.llm,
            identity=FakeIdentity(),
            bot_check=FakeBotCheck(),
            sessions=Sessions(MemorySessionStore(), KEY),
            tools=tools,
            actions=[BlockCard(self.cards)],
            audit=self.audit,
        )
        self.client = TestClient(app)

    def chat(self, token: str) -> list[tuple[str, dict[str, Any]]]:
        response = self.client.post(
            "/v1/chat",
            json={"message": "Perdí mi tarjeta terminada en 4417", "market": "US"},
            headers={"Authorization": f"Bearer {token}", "CF-Turnstile-Response": "solved"},
        )
        assert response.status_code == 200
        return parse_sse(response.text)

    def propose(self, token: str = "alice-old") -> tuple[str, str]:
        events = self.chat(token)
        session_id = next(data["session_id"] for name, data in events if name == "session")
        confirm = next(data for name, data in events if name == "confirm")
        return session_id, confirm["action_id"]

    def decide(
        self,
        session_id: str,
        action_id: str,
        token: str | None = "alice-recent",
        decision: str = "confirm",
        turnstile: str | None = "solved",
    ) -> Any:
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if turnstile is not None:
            headers["CF-Turnstile-Response"] = turnstile
        return self.client.post(
            f"/v1/actions/{action_id}",
            json={"session_id": session_id, "decision": decision},
            headers=headers,
        )

    def status(self) -> str:
        return self.cards.cards_of(ALICE_SUB)[0].status


@pytest.fixture
def world() -> World:
    return World()


def test_the_answer_ends_with_the_servers_summary_and_a_confirm_event(world: World) -> None:
    events = world.chat("alice-old")

    names = [name for name, _ in events]
    assert names[-2:] == ["confirm", "done"]
    confirm = events[-2][1]
    assert len(confirm["action_id"]) == 32
    assert confirm["summary"].startswith("¿Bloquear tu tarjeta de débito terminada en 4417?")
    text = "".join(data["delta"] for name, data in events if name == "message")
    assert text.endswith(confirm["summary"])
    assert world.status() == "active"


def test_the_button_without_step_up_is_403_and_after_step_up_runs_it(world: World) -> None:
    session_id, action_id = world.propose()

    refused = world.decide(session_id, action_id, token="alice-old")
    assert (refused.status_code, refused.json()) == (403, {"error": "step_up_required"})
    assert world.status() == "active"

    done = world.decide(session_id, action_id, token="alice-recent")
    assert done.status_code == 200
    assert done.json()["status"] == "executed"
    assert "bloqueé tu tarjeta terminada en 4417" in done.json()["message"]
    assert world.status() == "blocked"
    assert [r.decision for r in world.audit.records] == [
        "proposed",
        "denied",
        "confirmed",
        "executed",
    ]


def test_a_used_button_is_404(world: World) -> None:
    session_id, action_id = world.propose()
    world.decide(session_id, action_id)

    again = world.decide(session_id, action_id)

    assert (again.status_code, again.json()) == (404, {"error": "action_not_found"})


def test_declining_changes_nothing(world: World) -> None:
    session_id, action_id = world.propose()

    declined = world.decide(session_id, action_id, token="alice-old", decision="decline")

    assert declined.json()["status"] == "declined"
    assert world.status() == "active"


@pytest.mark.parametrize(
    ("token", "status", "error"),
    [
        (None, 401, "sign_in_required"),
        ("bob-recent", 404, "action_not_found"),  # someone else's: as if it didn't exist
        ("mallory-recent", 401, "invalid_token"),
    ],
)
def test_only_the_owner_can_press_the_button(
    world: World, token: str | None, status: int, error: str
) -> None:
    session_id, action_id = world.propose()

    response = world.decide(session_id, action_id, token=token)

    assert (response.status_code, response.json()) == (status, {"error": error})
    assert world.status() == "active"


def test_the_button_needs_the_bot_check(world: World) -> None:
    session_id, action_id = world.propose()

    response = world.decide(session_id, action_id, turnstile=None)

    assert (response.status_code, response.json()) == (403, {"error": "turnstile_required"})
    assert world.status() == "active"


@pytest.mark.parametrize("action_id", ["not-hex", "A" * 32, "a" * 31])
def test_a_malformed_action_id_is_404(world: World, action_id: str) -> None:
    session_id, _ = world.propose()

    assert world.decide(session_id, action_id).status_code == 404


def test_a_decision_must_be_confirm_or_decline(world: World) -> None:
    session_id, action_id = world.propose()

    assert world.decide(session_id, action_id, decision="sí").status_code == 422


def test_typing_yes_confirms_nothing(world: World) -> None:
    world.propose()

    # The model may even ask for the action again: that's a new proposal, never a confirmation.
    world.client.post(
        "/v1/chat",
        json={"message": "sí, confírmalo", "market": "US"},
        headers={"Authorization": "Bearer alice-recent", "CF-Turnstile-Response": "solved"},
    )

    assert world.status() == "active"


def test_the_endpoint_is_unavailable_without_action_tools() -> None:
    client = TestClient(create_app(llm=MockLLM(), identity=FakeIdentity()))
    response = client.post(
        f"/v1/actions/{'a' * 32}",
        json={"session_id": "b" * 32, "decision": "confirm"},
        headers={"Authorization": "Bearer alice-recent"},
    )

    assert (response.status_code, response.json()) == (503, {"error": "actions_unavailable"})


def test_action_tools_refuse_to_start_without_an_audit_log(world: World) -> None:
    with pytest.raises(RuntimeError, match="AUDIT_LOG"):
        create_app(
            llm=MockLLM(),
            sessions=Sessions(MemorySessionStore(), KEY),
            tools=InProcessToolProvider([Tool(BLOCK_CARD, block_card(world.cards))]),
            actions=[BlockCard(world.cards)],
        )


def test_action_tools_are_off_unless_turned_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ACTION_TOOLS", raising=False)
    assert action_tools_on() is False
    monkeypatch.setenv("ACTION_TOOLS", "on")
    assert action_tools_on() is True
    monkeypatch.setenv("ACTION_TOOLS", "yes")
    with pytest.raises(ValueError, match="Unknown ACTION_TOOLS"):
        action_tools_on()


def test_audit_log_choice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUDIT_LOG", raising=False)
    assert build_audit_log() is None
    monkeypatch.setenv("AUDIT_LOG", "neon")
    monkeypatch.setenv("NEON_API_URLS", json.dumps({"audit_writer": "postgresql://x@localhost/x"}))
    assert type(build_audit_log()).__name__ == "NeonAuditLog"  # connects on first record only
    monkeypatch.setenv("AUDIT_LOG", "nope")
    with pytest.raises(ValueError, match="Unknown AUDIT_LOG"):
        build_audit_log()

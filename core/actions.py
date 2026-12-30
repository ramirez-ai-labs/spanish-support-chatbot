"""Action tools: the model proposes, the customer confirms with a button, and every step is audited.

ADR 0008's rules, in one place for every cloud:

- **The model proposes; it never confirms.** An action the model asks for doesn't run. `propose`
  checks its arguments and ownership (a card that isn't the caller's is simply not found), stores a
  pending action in the caller's session for 5 minutes, and returns it with a summary the server
  wrote from the tool's own template. Typing «sí» confirms nothing.
- **Confirming is a button.** The page sends the decision to the API with the action's ID, which
  calls `decide`. That checks, now: the same owner, not expired, not used before (taking it out of
  the session is a version-checked save, so it works once), and step-up: `auth_time` within the last
  5 minutes. Without step-up the pending action stays, so the customer can sign in again and
  confirm it.
- **Audit fails closed.** Every state change is a row: proposed, confirmed, declined, expired,
  denied, executed or failed. The `confirmed` row is written before the tool runs, and if that write
  fails the action doesn't run. A proposal whose row can't be written isn't offered.
- **The result is the server's words** from the tool's result, with no second model call.

Rows carry the masked target and a hash of the arguments, never message text or a full number.
"""

import asyncio
import hashlib
import json
import logging
import secrets
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from core.identity import Caller, Tier, tier_allows
from core.ports import AuditLog, ToolProvider
from core.redaction import Redacted
from core.sessions import PendingAction, Session, SessionConflict, Sessions
from core.tools import Proposal, ToolCall, ToolError, ToolSpec

logger = logging.getLogger(__name__)

PENDING_SECONDS = 5 * 60  # as long as step-up lasts: enough to sign in again by email link
MAX_PENDING = 3  # per session; a fooled model proposing over and over replaces the oldest

Decision = Literal["proposed", "confirmed", "declined", "expired", "denied", "executed", "failed"]

# What the customer's button sends, as the session keeps the turn: never typed text.
CONFIRMED_TURN = "Confirmo."
DECLINED_TURN = "No, cancela."
DECLINED_REPLY = "De acuerdo: no hice ningún cambio."
FAILED_REPLY = "No pude completar la acción. Inténtalo de nuevo en un momento."


class Action(Protocol):
    """One action tool's server side. `spec.action` is True; its handler runs through the
    ToolProvider, which checks step-up and confirmation again."""

    spec: ToolSpec

    async def propose(
        self, caller: Caller, arguments: Mapping[str, Any], market: str | None
    ) -> Proposal:
        """Checks the model's arguments and the caller's ownership; raises ToolError with a reason
        the model may see. Reads no more than the read-only tools already show this caller."""
        ...

    def done_message(self, result: Mapping[str, Any]) -> str:
        """The customer's message for a result that ran, from the tool's own template."""
        ...


@dataclass(frozen=True)
class AuditRecord:
    action_id: str
    actor_sub: str
    actor_tier: str  # signed_in or step_up, at the moment of this decision
    auth_time: int  # Unix seconds of the caller's last actual sign-in
    tool: str
    target: str | None  # masked
    arguments_sha256: str
    decision: Decision
    reason: str | None  # a code, for denied and failed
    cloud: str
    trace_id: str | None


class AuditUnavailable(Exception):
    """The row wasn't stored. Carries no detail."""


class ActionRefused(Exception):
    """`decide` refused before anything ran. `reason` is a code, safe to log and to show."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Decided:
    status: Literal["executed", "declined", "failed"]
    message: str  # the server's words, for the page


def arguments_sha256(arguments: Mapping[str, Any]) -> str:
    """Identifies exactly what ran without storing it: the same arguments always hash the same."""
    canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


class Actions:
    def __init__(
        self,
        actions: Iterable[Action],
        tools: ToolProvider,
        audit: AuditLog,
        sessions: Sessions,
        cloud: str = "local",
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._actions = {action.spec.name: action for action in actions}
        self._tools = tools
        self._audit = audit
        self._sessions = sessions
        self._cloud = cloud
        self._clock = clock

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self._actions)

    async def propose(
        self, caller: Caller, session: Session | None, call: ToolCall, trace_id: str | None
    ) -> PendingAction:
        """Stores the model's proposal in the session, which the chat then saves. Raises ToolError:
        the model gets the reason and nothing is offered."""
        action = self._actions.get(call.name)
        if action is None:
            raise ToolError("unknown_tool")
        if caller.sub is None or caller.tier is Tier.ANONYMOUS:
            raise ToolError("sign_in_required")
        if session is None or session.sub != caller.sub:
            raise ToolError("action_unavailable")  # no store to keep it in: nothing to confirm
        proposal = await action.propose(caller, call.arguments, session.market)
        now = self._clock()
        pending = PendingAction(
            id=secrets.token_hex(16),
            tool=action.spec.name,
            arguments=dict(proposal.arguments),
            summary=proposal.summary,
            target=proposal.target,
            expires_at=now + PENDING_SECONDS,
        )
        try:
            await self._record(caller, pending, "proposed", None, trace_id)
        except AuditUnavailable:
            raise ToolError("action_unavailable") from None
        live = [p for p in session.pending if p.expires_at > now]
        session.pending = [*live[-(MAX_PENDING - 1) :], pending]
        return pending

    async def decide(
        self,
        caller: Caller,
        session_id: str,
        action_id: str,
        confirm: bool,
        trace_id: str | None,
    ) -> Decided:
        """The customer's button. Raises ActionRefused before anything runs."""
        if caller.sub is None or caller.tier is Tier.ANONYMOUS:
            raise ActionRefused("sign_in_required")
        try:
            session = await asyncio.to_thread(self._sessions.find, caller, session_id)
        except Exception as exc:  # SessionUnavailable, or anything else from the store
            logger.warning("action_session_error type=%s", type(exc.__cause__ or exc).__name__)
            raise ActionRefused("actions_unavailable") from None
        pending = next((p for p in session.pending if p.id == action_id), None) if session else None
        if session is None or pending is None:
            # Unknown, used, another owner's, or another session's: all look the same.
            raise ActionRefused("action_not_found")

        if pending.expires_at <= self._clock():
            await self._take(session, pending, required=False)
            await self._record_quietly(caller, pending, "expired", None, trace_id)
            raise ActionRefused("action_expired")

        if not confirm:
            await self._take(session, pending, required=True)
            await self._record_quietly(caller, pending, "declined", None, trace_id)
            await self._remember(session, DECLINED_TURN, DECLINED_REPLY)
            return Decided("declined", DECLINED_REPLY)

        if not tier_allows(caller.tier, Tier.STEP_UP):
            # It stays pending: the customer signs in again and presses the button again.
            await self._record_quietly(caller, pending, "denied", "step_up_required", trace_id)
            raise ActionRefused("step_up_required")

        await self._take(session, pending, required=True)  # single use, from here on
        try:
            await self._record(caller, pending, "confirmed", None, trace_id)
        except AuditUnavailable:
            raise ActionRefused("audit_unavailable") from None  # not recorded, so it never runs

        action = self._actions[pending.tool]
        try:
            result = await self._tools.call(caller, pending.tool, pending.arguments, confirmed=True)
            content = result.content
            if "error" in content:
                raise ToolError(str(content["error"]))
        except ToolError as exc:
            await self._record_quietly(caller, pending, "failed", exc.reason, trace_id)
            await self._remember(session, CONFIRMED_TURN, FAILED_REPLY)
            return Decided("failed", FAILED_REPLY)
        except Exception as exc:  # the store: whether it ran is unknown, so it's recorded so
            logger.warning("action_error tool=%s type=%s", pending.tool, type(exc).__name__)
            await self._record_quietly(caller, pending, "failed", "tool_unavailable", trace_id)
            return Decided("failed", FAILED_REPLY)

        await self._record_quietly(caller, pending, "executed", None, trace_id)
        message = action.done_message(content)
        await self._remember(session, CONFIRMED_TURN, message)
        return Decided("executed", message)

    async def _take(self, session: Session, pending: PendingAction, required: bool) -> None:
        """Removes the pending action with a version-checked save: only one request can."""
        session.pending = [p for p in session.pending if p.id != pending.id]
        try:
            await asyncio.to_thread(self._sessions.save, session)
        except SessionConflict:
            if required:
                raise ActionRefused("action_not_found") from None  # another request took it
        except Exception as exc:
            if required:
                logger.warning("action_session_error type=%s", type(exc.__cause__ or exc).__name__)
                raise ActionRefused("actions_unavailable") from None

    async def _remember(self, session: Session, question: str, answer: str) -> None:
        """The decision as a turn, so the model knows what happened. Memory is a convenience."""
        session.add_turn(Redacted(question), answer)
        try:
            await asyncio.to_thread(self._sessions.save, session)
        except Exception as exc:
            logger.info("action_turn_not_saved type=%s", type(exc).__name__)

    async def _record(
        self,
        caller: Caller,
        pending: PendingAction,
        decision: Decision,
        reason: str | None,
        trace_id: str | None,
    ) -> None:
        assert caller.sub is not None
        record = AuditRecord(
            action_id=pending.id,
            actor_sub=caller.sub,
            actor_tier=caller.tier.value,
            auth_time=caller.auth_time or 0,
            tool=pending.tool,
            target=pending.target,
            arguments_sha256=arguments_sha256(pending.arguments),
            decision=decision,
            reason=reason,
            cloud=self._cloud,
            trace_id=trace_id,
        )
        await asyncio.to_thread(self._audit.record, record)
        logger.info("action_audit tool=%s decision=%s", pending.tool, decision)

    async def _record_quietly(
        self,
        caller: Caller,
        pending: PendingAction,
        decision: Decision,
        reason: str | None,
        trace_id: str | None,
    ) -> None:
        """For rows after which nothing more can run, or the action already ran: a lost row is
        logged by its decision, and the customer's answer stands."""
        try:
            await self._record(caller, pending, decision, reason, trace_id)
        except AuditUnavailable:
            logger.error("audit_error tool=%s decision=%s", pending.tool, decision)

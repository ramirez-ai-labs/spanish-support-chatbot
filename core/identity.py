"""Caller identity and access tiers, shared by every cloud.

The tier comes from the token validated on this call, never from the conversation. Adapters only
verify tokens; the step-up rule lives here so it is the same on Firebase, Entra and Cognito.
"""

from dataclasses import dataclass
from enum import StrEnum

# Step-up: action tools need a sign-in this recent (email code or re-login).
STEP_UP_WINDOW_SECONDS = 5 * 60


class Tier(StrEnum):
    ANONYMOUS = "anonymous"  # policy answers only
    SIGNED_IN = "signed_in"  # plus read-only tools
    STEP_UP = "step_up"  # plus action tools


_RANK = {Tier.ANONYMOUS: 0, Tier.SIGNED_IN: 1, Tier.STEP_UP: 2}


def tier_allows(held: Tier, required: Tier) -> bool:
    """Tiers are ordered: step-up can do everything signed-in can, and more."""
    return _RANK[held] >= _RANK[required]


class IdentityUnavailable(Exception):
    """The provider's signing keys couldn't be fetched, so no token can be checked right now.

    The API refuses with 503, failing closed, and the page keeps its session: the token itself
    may be fine, so this must never look like an invalid token.
    """


class InvalidToken(Exception):
    """The token failed verification. `reason` is a short code, safe to log; never the token."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class VerifiedToken:
    sub: str  # the identity provider's stable user ID
    auth_time: int  # Unix seconds of the user's last actual sign-in
    # A custom claim set by a script, never self-service: may read the handoff queue (ADR 0008).
    staff: bool = False


@dataclass(frozen=True)
class Caller:
    tier: Tier
    sub: str | None = None
    auth_time: int | None = None  # from the token; None when anonymous. Recorded in the audit log
    staff: bool = False


ANONYMOUS = Caller(Tier.ANONYMOUS)


def caller_for(token: VerifiedToken, now: float) -> Caller:
    signed_in_for = now - token.auth_time
    tier = Tier.STEP_UP if signed_in_for <= STEP_UP_WINDOW_SECONDS else Tier.SIGNED_IN
    return Caller(tier, token.sub, token.auth_time, token.staff)

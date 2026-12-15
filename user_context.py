"""Per-turn user context shared by tools and the Purview middleware.

The host stores the Teams SSO token (audience = Blueprint) for the current turn. Tools and Purview ask for a
Microsoft Graph token, which is minted on demand through the Agent ID OBO exchange, so every Graph call (including
Purview processContent) is made as the signed-in user and attributed to the Agent Identity app.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from agent_id_auth import obo_token

GRAPH_SCOPE = "https://graph.microsoft.com/.default"

_user_assertion: ContextVar[str | None] = ContextVar("maf_obo_user_assertion", default=None)


@contextmanager
def user_turn(user_assertion: str | None) -> Iterator[None]:
    reset = _user_assertion.set(user_assertion)
    try:
        yield
    finally:
        _user_assertion.reset(reset)


def current_user_assertion() -> str | None:
    return _user_assertion.get()


class SignInRequired(RuntimeError):
    """Raised when a tool needs the user's identity but the turn has no user token."""


async def graph_token() -> str:
    """Delegated Graph token for the current user; also the Purview middleware's token provider."""

    assertion = _user_assertion.get()
    if not assertion:
        raise SignInRequired("No signed-in user for this turn")
    return await obo_token(assertion, GRAPH_SCOPE)

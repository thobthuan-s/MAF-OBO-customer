"""Per-turn user context shared by tools and the Purview middleware.

The host stores the Teams SSO token (audience = Blueprint) for the current turn. Tools and Purview ask for a
Microsoft Graph token, which is minted on demand through the Agent ID OBO exchange, so every Graph call (including
Purview processContent) is made as the signed-in user and attributed to the Agent Identity app.

The host also stores the Bot conversation ID. The model runs with ``store=False``, so the agent never puts a
conversation ID in the chat options; the Purview middleware reads it from here instead.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from agent_id_auth import obo_token

GRAPH_SCOPE = "https://graph.microsoft.com/.default"

_user_assertion: ContextVar[str | None] = ContextVar("maf_obo_user_assertion", default=None)
_conversation_id: ContextVar[str | None] = ContextVar("maf_obo_conversation_id", default=None)


@contextmanager
def user_turn(user_assertion: str | None, conversation_id: str | None = None) -> Iterator[None]:
    reset_user = _user_assertion.set(user_assertion)
    reset_conversation = _conversation_id.set(conversation_id)
    try:
        yield
    finally:
        _conversation_id.reset(reset_conversation)
        _user_assertion.reset(reset_user)


def current_user_assertion() -> str | None:
    return _user_assertion.get()


def current_conversation_id() -> str | None:
    """Bot conversation ID of the current turn (the ID Agent 365 records carry as ConversationId)."""

    return _conversation_id.get()


class SignInRequired(RuntimeError):
    """Raised when a tool needs the user's identity but the turn has no user token."""


async def graph_token() -> str:
    """Delegated Graph token for the current user; also the Purview middleware's token provider."""

    assertion = _user_assertion.get()
    if not assertion:
        raise SignInRequired("No signed-in user for this turn")
    return await obo_token(assertion, GRAPH_SCOPE)

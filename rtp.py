"""Agent 365 real-time threat protection context: the user's message plus recent history for this conversation.

It's posted to ``/agents/real-time-threat-protection/chat-message`` (keyed by the Bot conversation ID and activity ID)
so tool calls in the turn can be judged with the conversation in view. A failure is logged and never fails the turn.

The tooling SDK's ``send_chat_history`` posts without a token, and the gateway then can't resolve the tenant
(400 ``TenantIdInvalid``). The request is therefore built with the SDK's model and endpoint but sent with the Agent
Identity's app-only token for the tooling gateway audience; the gateway takes the tenant from that token.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import datetime, timezone
from typing import Any

import httpx

from config import settings

logger = logging.getLogger(__name__)

# Agent 365 tooling gateway audience; the Agent Identity's app-only token needs no extra permission grant.
TOOLING_GATEWAY_SCOPE = "ea9ffc3e-8a23-4a7d-836d-234d7c7565c1/.default"

_history: dict[str, deque[tuple[str, str, datetime]]] = {}


def remember(conversation_id: str, role: str, content: str) -> None:
    if not content.strip():
        return
    turns = _history.setdefault(conversation_id, deque(maxlen=settings.rtp_chat_history_max_messages))
    turns.append((role, content, datetime.now(timezone.utc)))


async def send_chat_history(conversation_id: str, turn_context: Any, user_message: str | None = None) -> bool:
    """Send this turn's message and the earlier history; True when the platform accepted it.

    ``user_message`` replaces the activity text for turns without one, such as an approval card submit, so the
    platform still gets context for the turn in which the approved tool actually runs.
    """

    if not (settings.enable_rtp_chat_history and turn_context is not None):
        return False
    from microsoft_agents_a365.runtime.utility import Utility
    from microsoft_agents_a365.tooling.models import ChatHistoryMessage, ChatMessageRequest
    from microsoft_agents_a365.tooling.utils.utility import get_chat_history_endpoint

    from agent_id_auth import agent_app_token

    activity = turn_context.activity
    messages = [
        ChatHistoryMessage(role=role, content=content, timestamp=at)
        for role, content, at in _history.get(conversation_id, ())
    ]
    try:
        request = ChatMessageRequest(
            conversation_id=activity.conversation.id,
            message_id=activity.id,
            user_message=activity.text or user_message or "",
            chat_history=messages,
        )
        token = await asyncio.to_thread(agent_app_token, TOOLING_GATEWAY_SCOPE)
        async with httpx.AsyncClient(timeout=settings.rtp_timeout_seconds) as client:
            response = await client.post(
                get_chat_history_endpoint(),
                content=request.model_dump_json(by_alias=True),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "User-Agent": Utility.get_user_agent_header("AgentFramework"),
                },
            )
    except Exception as exc:  # noqa: BLE001 - protection context is best effort
        logger.warning("RTP chat history not sent: %r", exc)
        return False
    if response.status_code != 200:
        logger.warning("RTP chat history rejected: HTTP %s %s", response.status_code, response.text[:300])
        return False
    logger.info("RTP chat history sent (%d earlier messages)", len(messages))
    return True

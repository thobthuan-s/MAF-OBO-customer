"""MAF agent: Azure OpenAI chat client with Purview chat middleware, plus the news and profile tools.

The model is called through the Responses API by default (``store=False``, so the conversation stays in the agent's
session where Purview and compaction can see it). Each model call carries at most ``HISTORY_TOKEN_BUDGET`` estimated
tokens: older tool calls are dropped whole (call, reasoning and result together), then the oldest messages. Old tool
calls aren't summarised: the model copied the "[Tool results: …]" summary messages into its own replies.

``PurviewChatPolicyMiddleware`` (not the agent-level ``PurviewPolicyMiddleware``) is used because it evaluates every
model call, so tool results (news items, Graph data) are checked before the model reads them, and a blocked reply is
replaced before the turn is stored ([Learn](https://learn.microsoft.com/agent-framework/integrations/by-component/middleware/purview)).
Its token provider is the per-turn OBO Graph token: Purview takes the user from ``oid`` and the policy location from
the Agent Identity app ID, so a DLP policy scoped to that app ID applies.
By default it's wrapped by ``purview_delta.NewMessagesPurviewChatMiddleware`` so each message is sent once per
conversation rather than the whole history on every model call.

Approval gate: tools in ``MCP_APPROVAL_TOOLS`` make the run stop before the call with a ``function_approval_request``
(the tool name and its exact arguments). The request is kept per conversation; the host shows it on a card and
``resolve_approval`` resumes the run with the decision on the same session. Agent Framework binds the response to the
request it recorded in that session, so an approval can't be replayed or forged from message history. A new message
while an approval is open, or an expired approval, settles it as rejected first, so the call never stays half-open.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_framework import (
    Agent,
    AgentSession,
    CharacterEstimatorTokenizer,
    Content,
    Message,
    SelectiveToolCallCompactionStrategy,
    SlidingWindowStrategy,
    TokenBudgetComposedStrategy,
)
from agent_framework.microsoft import PurviewAppLocation, PurviewChatPolicyMiddleware, PurviewLocationType, PurviewSettings
from agent_framework.openai import OpenAIChatClient, OpenAIChatCompletionClient
from azure.identity.aio import AzureCliCredential, ManagedIdentityCredential

from config import settings
from purview_delta import ConversationPurviewChatMiddleware, NewMessagesPurviewChatMiddleware
from rtp import remember, send_chat_history
from tools import ALL_TOOLS
from tools.mcp_servers import arm_query_page_size, policy_block_result, user_mcp_tools
from user_context import graph_token

logger = logging.getLogger(__name__)

_PROMPT = Path(__file__).with_name("agent-prompt.txt")
_agent: Agent | None = None
_sessions: dict[str, AgentSession] = {}


@dataclass
class PendingApproval:
    """Tool calls waiting for the requester's decision, as Agent Framework recorded them."""

    requests: list[Content]
    requester: str | None = None
    created: float = field(default_factory=time.time)

    @property
    def code(self) -> str:
        """Short code shown on the card; a decision must carry it, so it applies to these exact calls only."""
        ids = "|".join(str(r.id) for r in self.requests)
        return hashlib.sha256(ids.encode()).hexdigest()[:6].upper()

    @property
    def calls(self) -> list[tuple[str, dict[str, Any]]]:
        """(tool name, arguments) of each call, for display."""
        result = []
        for request in self.requests:
            call = request.function_call
            arguments = call.arguments if call is not None else {}
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments or "{}")
                except ValueError:
                    arguments = {"arguments": arguments}
            result.append((call.name if call is not None else "<unknown>", arguments if isinstance(arguments, dict) else {}))
        return result

    @property
    def expired(self) -> bool:
        return time.time() - self.created > settings.approval_timeout_minutes * 60


_pending: dict[str, PendingApproval] = {}


def purview_middleware() -> PurviewChatPolicyMiddleware:
    purview_settings = PurviewSettings(
        app_name=settings.purview_app_name,
        app_version=settings.purview_app_version,
        blocked_prompt_message=settings.purview_blocked_prompt_message,
        blocked_response_message=settings.purview_blocked_response_message,
    )
    if settings.tenant_id:
        purview_settings["tenant_id"] = settings.tenant_id
    if settings.agent_identity_app_id:
        purview_settings["purview_app_location"] = PurviewAppLocation(
            location_type=PurviewLocationType.APPLICATION, location_value=settings.agent_identity_app_id
        )
    middleware = (
        NewMessagesPurviewChatMiddleware if settings.purview_new_messages_only else ConversationPurviewChatMiddleware
    )
    return middleware(graph_token, purview_settings)


def model_options() -> dict[str, Any] | None:
    """Request options for the configured API: reasoning effort, and no service-side storage on the Responses API."""
    effort = settings.model_reasoning_effort
    if settings.azure_openai_api == "responses":
        return {"store": False, **({"reasoning": {"effort": effort}} if effort else {})}
    return {"reasoning_effort": effort} if effort else None


def history_compaction() -> TokenBudgetComposedStrategy | None:
    if settings.history_token_budget <= 0:
        return None
    return TokenBudgetComposedStrategy(
        token_budget=settings.history_token_budget,
        tokenizer=CharacterEstimatorTokenizer(),
        strategies=[
            SelectiveToolCallCompactionStrategy(keep_last_tool_call_groups=settings.history_keep_tool_results),
            SlidingWindowStrategy(keep_last_groups=settings.history_keep_groups),
        ],
    )


def build_agent() -> Agent:
    credential = (
        ManagedIdentityCredential(client_id=settings.managed_identity_client_id)
        if settings.managed_identity_client_id
        else AzureCliCredential()
    )
    # Client-level function middleware runs for every tool call, including the per-turn MCP tools.
    middleware = [
        *([purview_middleware()] if settings.enable_purview else []),
        arm_query_page_size,
        policy_block_result,
    ]
    if settings.azure_openai_api == "responses":
        client = OpenAIChatClient(
            model=settings.azure_openai_deployment,
            azure_endpoint=settings.azure_openai_endpoint,
            credential=credential,
            middleware=middleware,
        )
    else:
        client = OpenAIChatCompletionClient(
            model=settings.azure_openai_deployment,
            azure_endpoint=settings.azure_openai_endpoint,
            api_version=settings.azure_openai_api_version,
            credential=credential,
            middleware=middleware,
        )
    logger.info(
        "MAF-OBO agent: %d tools, model=%s via %s, reasoning_effort=%s, history budget=%d tokens, "
        "purview=%s (new messages only=%s)",
        len(ALL_TOOLS),
        settings.azure_openai_deployment,
        settings.azure_openai_api,
        settings.model_reasoning_effort or "<model default>",
        settings.history_token_budget,
        settings.enable_purview,
        settings.purview_new_messages_only,
    )
    # MAF stamps Agent.id on its invoke_agent span (baggage can't override it); the Agent 365 exporter groups and
    # authenticates by that ID, so it must be the Agent Identity app ID rather than MAF's random default.
    return Agent(
        client=client,
        instructions=_PROMPT.read_text(encoding="utf-8").replace("{AGENT_NAME}", settings.agent_name),
        id=settings.agent_identity_app_id or None,
        name=settings.agent_name,
        description=settings.agent_description,
        tools=ALL_TOOLS,
        default_options=model_options(),
        # Applied before every model call, including each step of the tool loop.
        compaction_strategy=history_compaction(),
    )


async def _run(agent_input: str | Message, conversation_id: str, turn_context: Any, rtp_message: str | None = None) -> Any:
    global _agent
    _agent = _agent or build_agent()
    session = _sessions.get(conversation_id)
    if session is None:
        session = _sessions[conversation_id] = _agent.create_session(session_id=conversation_id)
    # Real-time protection context is sent while the MCP servers connect, and before any tool can run.
    rtp = asyncio.create_task(send_chat_history(conversation_id, turn_context, rtp_message))
    try:
        # Work IQ and AI Gateway MCP tools are connected per turn with this user's tokens and closed when the turn ends.
        async with user_mcp_tools(turn_context) as mcp_tools:
            await rtp
            return await _agent.run(agent_input, session=session, tools=mcp_tools or None)
    finally:
        rtp.cancel()


def approval_text(pending: PendingApproval) -> str:
    """Plain-text form of the approval request (the card's fallback, and what's remembered for RTP)."""
    calls = "; ".join(f"{name}({', '.join(f'{k}={_short(v)}' for k, v in args.items())})" for name, args in pending.calls)
    return (
        f"Approval needed before I run {calls}. Reply 'approve {pending.code}' or 'reject {pending.code}' "
        f"(open for {settings.approval_timeout_minutes} minutes)."
    )


def _short(value: Any, limit: int = 80) -> str:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _finish(conversation_id: str, user_text: str, response: Any, requester: str | None) -> str:
    requests = [r for r in response.user_input_requests if r.type == "function_approval_request"]
    if requests:
        pending = _pending[conversation_id] = PendingApproval(requests, requester)
        logger.info(
            "Approval requested (MAF-OBO approval gate): code=%s tools=%s conversation=%s",
            pending.code,
            [name for name, _ in pending.calls],
            conversation_id,
        )
        reply = response.text or approval_text(pending)
    else:
        reply = response.text or "I don't have an answer for that."
    remember(conversation_id, "user", user_text)
    remember(conversation_id, "assistant", reply)
    return reply


async def _decide(conversation_id: str, pending: PendingApproval, approved: bool, turn_context: Any, why: str) -> Any:
    _pending.pop(conversation_id, None)
    logger.info(
        "Approval %s (MAF-OBO approval gate): code=%s tools=%s reason=%s conversation=%s",
        "granted" if approved else "rejected",
        pending.code,
        [name for name, _ in pending.calls],
        why,
        conversation_id,
    )
    responses = [request.to_function_approval_response(approved=approved) for request in pending.requests]
    calls = "; ".join(f"{name}({', '.join(f'{k}={_short(v)}' for k, v in args.items())})" for name, args in pending.calls)
    rtp_message = f"[{'Approved' if approved else 'Rejected'} by the user: {calls}]"
    return await _run(Message(role="user", contents=responses), conversation_id, turn_context, rtp_message)


def pending_approval(conversation_id: str) -> PendingApproval | None:
    return _pending.get(conversation_id)


async def run_turn(message: str, conversation_id: str, turn_context: Any = None, requester: str | None = None) -> str:
    pending = _pending.get(conversation_id)
    if pending is not None:
        # The user moved on without deciding: settle the open call as rejected so it never stays half-open.
        await _decide(conversation_id, pending, False, turn_context, "superseded by a new message")
    response = await _run(message, conversation_id, turn_context)
    return _finish(conversation_id, message, response, requester)


async def resolve_approval(
    conversation_id: str, code: str, approved: bool, turn_context: Any = None, approver: str | None = None
) -> str:
    """Resume the run with the user's decision on the pending calls identified by ``code``."""

    pending = _pending.get(conversation_id)
    if pending is None or pending.code != code.upper():
        return "There's no pending approval with that code in this conversation."
    if pending.requester and approver != pending.requester:
        logger.warning("Approval refused: approver %s isn't the requester (conversation %s)", approver, conversation_id)
        return "Only the person who made the request can approve it."
    why = "user decision"
    if pending.expired:
        approved, why = False, "expired"
    response = await _decide(conversation_id, pending, approved, turn_context, why)
    decision = "approved" if approved else ("rejected (expired)" if why == "expired" else "rejected")
    return _finish(conversation_id, f"[{decision} {', '.join(n for n, _ in pending.calls)}]", response, approver)

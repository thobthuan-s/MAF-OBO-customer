"""Teams custom engine agent host on the Microsoft 365 Agents SDK.

Settings come from environment variables in the SDK's format (``CONNECTIONS__…``, ``AGENTAPPLICATION__…``); see
``.env.example``. The ``SSO`` user-authorization handler is bound to the Azure Bot OAuth connection: the SDK runs the
Teams SSO flow (OAuth card, ``signin/tokenExchange``, ``signin/verifyState``) and the route only runs once the user is
signed in. The token it returns has the Blueprint as audience and feeds the Agent ID OBO exchange.

Replies go through the SDK's streaming response: an informative "Working on it…" goes out at once and the SDK keeps
M365 Copilot waiting (up to ~105 s) instead of its 45 s timeout dropping a slower answer.

Approval gate: when a turn stops on a tool that needs approval (``MCP_APPROVAL_TOOLS``), the reply is an Adaptive Card
with the tool and its exact arguments, and Approve / Reject buttons (``Action.Submit``, a normal message turn, so the
30-60 s resume isn't cut off by an invoke timeout). Typing ``approve <code>`` / ``reject <code>`` works too, for clients
that don't post card submits. Either way the host matches the decision to the pending call by its code and the
requester's object ID; the model never interprets it.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from os import environ
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from aiohttp.web import Application, Request, Response, json_response, run_app
from aiohttp.web_middlewares import middleware
from dotenv import load_dotenv
from microsoft_agents.activity import Attachment, load_configuration_from_env
from microsoft_agents.activity.config import Configuration
from microsoft_agents.authentication.msal import MsalConnectionManager
from microsoft_agents.hosting.aiohttp import CloudAdapter, jwt_authorization_middleware, start_agent_process
from microsoft_agents.hosting.core import (
    AgentApplication,
    Authorization,
    MemoryStorage,
    TurnContext,
    TurnState,
)

from config import settings
from observability import record_output, turn_baggage
from user_context import user_turn

logger = logging.getLogger(__name__)

def welcome() -> str:
    return (
        f"Hi, I'm **{settings.agent_name}**. I work with your own access: security and Azure news, your mail and "
        "SharePoint, Microsoft Learn, and your Azure resources."
    )
_PUBLIC_PATHS = {"/api/health", "/eval/invoke"}


def conversation_key(source: str | None) -> str:
    """Stable, non-reversible conversation key for session history."""

    return str(uuid5(NAMESPACE_URL, f"maf-obo:{source or 'local-eval'}"))


APPROVAL_VERB = "maf_obo_approval"
_APPROVAL_TEXT = re.compile(r"^\s*(approve|reject)\s+([0-9A-Fa-f]{6})\s*[.!]?\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class ApprovalDecision:
    code: str
    approved: bool


def approval_decision(activity: Any) -> ApprovalDecision | None:
    """The user's decision on a pending approval: a card submit, or a typed ``approve|reject <code>``."""

    value = getattr(activity, "value", None)
    if isinstance(value, dict) and value.get("verb") == APPROVAL_VERB:
        return ApprovalDecision(str(value.get("code") or "").upper(), value.get("approved") is True)
    match = _APPROVAL_TEXT.match(getattr(activity, "text", None) or "")
    if match:
        return ApprovalDecision(match.group(2).upper(), match.group(1).lower() == "approve")
    return None


_ARGUMENT_LABELS = {
    "filename": "File name",
    "documentLibraryId": "Library",
    "parentFolderId": "Folder",
    "contentText": "Content",
}


def _display(name: str, value: Any) -> str:
    if name == "documentLibraryId" and value == "me":
        return "Your OneDrive"
    if name == "parentFolderId" and value in (None, "", "root"):
        return "Top folder"
    text = value if isinstance(value, str) else str(value)
    return text if len(text) <= 400 else text[:399] + "…"


async def deliver(stream: Any, reply: str, pending: Any = None) -> None:
    """Finish the streamed reply: the text, plus the approval card when a tool call is waiting for a decision."""

    if pending is not None:
        stream.set_attachments([approval_card(pending)])
    stream.queue_text_chunk(reply)
    await stream.end_stream()


def progress_text(decision: ApprovalDecision | None) -> str:
    """Informative update shown while the turn runs."""

    if decision is None:
        return "Working on it…"
    return "Approved, making the change…" if decision.approved else "Rejected, letting the agent know…"


def approval_card(pending: Any) -> Attachment:
    """Adaptive Card asking the requester to approve or reject the pending tool calls, with their exact arguments."""

    body: list[dict[str, Any]] = [
        {"type": "TextBlock", "text": "Approval needed", "weight": "Bolder", "size": "Medium"},
        {
            "type": "TextBlock",
            "wrap": True,
            "text": f"{settings.agent_name} wants to make a change as you. Nothing happens unless you approve.",
        },
    ]
    for name, arguments in pending.calls:
        body.append({"type": "TextBlock", "text": f"**{name}**", "wrap": True, "spacing": "Medium"})
        body.append(
            {
                "type": "FactSet",
                "facts": [{"title": _ARGUMENT_LABELS.get(k, k), "value": _display(k, v)} for k, v in arguments.items()],
            }
        )
    body.append(
        {
            "type": "TextBlock",
            "wrap": True,
            "isSubtle": True,
            "size": "Small",
            "text": f"Code {pending.code}: you can also reply 'approve {pending.code}' or 'reject {pending.code}'. "
            f"Open for {settings.approval_timeout_minutes} minutes.",
        }
    )
    actions = [
        {
            "type": "Action.Submit",
            "title": title,
            "style": style,
            "data": {"verb": APPROVAL_VERB, "code": pending.code, "approved": approved},
        }
        for title, style, approved in (("Approve", "positive", True), ("Reject", "destructive", False))
    ]
    card = {
        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
        "type": "AdaptiveCard",
        "version": "1.5",
        "body": body,
        "actions": actions,
    }
    return Attachment(content_type="application/vnd.microsoft.card.adaptive", content=card)


def attached_files(activity: Any) -> str:
    """Files the user attached to the message, as text for the model.

    Teams sends a file as an attachment (``reference`` / ``file.download.info``) and leaves it out of
    ``activity.text``. Without this the model only sees the file name in the text and can't find the file. The
    pre-authorised ``downloadUrl`` isn't passed on: the agent reads the file with the user's own access through the
    Work IQ SharePoint tools, so labels, encryption and DLP still apply.
    """
    files = []
    for attachment in getattr(activity, "attachments", None) or []:
        content_type = attachment.content_type or ""
        if content_type.startswith("text/html") or "card" in content_type:
            continue
        content = attachment.content if isinstance(attachment.content, dict) else {}
        url = attachment.content_url or content.get("webUrl") or ""
        logger.info("Attachment: %s %s", content_type, attachment.name)
        files.append(f"- {attachment.name or 'file'}" + (f" ({url})" if url else ""))
    if not files:
        return ""
    return (
        "\n\nAttached files (stored in the user's OneDrive or SharePoint; look each one up with the SharePoint tools "
        "in this turn before answering about it):\n" + "\n".join(files)
    )


def _exception_chain(exc: BaseException | None) -> list[BaseException]:
    chain: list[BaseException] = []
    while exc is not None and all(exc is not seen for seen in chain):
        chain.append(exc)
        exc = exc.__cause__ or exc.__context__
    return chain


def is_content_filter_block(exc: BaseException | None) -> bool:
    """True when the model call (or something it caused) was stopped by the Azure OpenAI content filter."""

    return any("ContentFilter" in type(e).__name__ or "content_filter" in str(e) for e in _exception_chain(exc))


def is_cyber_risk_block(exc: BaseException | None) -> bool:
    """True when the model provider's cybersecurity classifier refused the call (HTTP 400, no alert is raised)."""

    return any("cybersecurity risk" in str(e).lower() for e in _exception_chain(exc))


def blocked_reply(exc: BaseException) -> str:
    """What the user sees when a turn fails: the policy that stopped it, if one did."""

    if is_content_filter_block(exc):
        return settings.content_filter_message
    if is_cyber_risk_block(exc):
        # Logged with a fixed marker: this block leaves no Defender alert, only an ErrorMessage on the agent's records.
        logger.warning("Model provider cyber classifier blocked the turn (ModelProvider_CyberClassifier)")
        return settings.cyber_risk_message
    return "Sorry, I couldn't complete that request. Please try again."


async def answer(
    message: str,
    user_assertion: str | None,
    context: TurnContext | None = None,
    decision: ApprovalDecision | None = None,
) -> str:
    from agent import resolve_approval, run_turn

    activity = context.activity if context else None
    source = activity.conversation.id if activity and activity.conversation else None
    channel = str(activity.channel_id or "msteams") if activity else "local-eval"
    caller = activity.from_property if activity else None
    caller_oid = getattr(caller, "aad_object_id", None)
    # Telemetry and Purview carry the Bot conversation ID so runtime spans and Purview interactions can be joined to
    # the channel's records; the derived key only indexes in-memory session history.
    telemetry_conversation_id = source or conversation_key(None)
    with (
        user_turn(user_assertion, telemetry_conversation_id),
        turn_baggage(telemetry_conversation_id, user_assertion, channel, caller),
    ):
        key = conversation_key(source)
        if decision is not None:
            reply = await resolve_approval(key, decision.code, decision.approved, context, approver=caller_oid)
        else:
            reply = await run_turn(message, key, context, requester=caller_oid)
        record_output(telemetry_conversation_id, reply, user_assertion, caller)
        return reply


def create_agent_app() -> tuple[AgentApplication, CloudAdapter, Configuration]:
    load_dotenv(".env.local")
    sdk_config = load_configuration_from_env(environ)
    storage = MemoryStorage()
    connections = MsalConnectionManager(config=sdk_config)
    agent_app = AgentApplication[TurnState](
        storage=storage,
        authorization=Authorization(storage, connections, config=sdk_config),
        **sdk_config,
    )
    handler = settings.sso_auth_handler

    @agent_app.conversation_update("membersAdded")
    async def on_members_added(context: TurnContext, _state: TurnState) -> None:
        await context.send_activity(welcome())

    @agent_app.message("/help")
    async def on_help(context: TurnContext, _state: TurnState) -> None:
        await context.send_activity(welcome())

    @agent_app.activity("message", auth_handlers=[handler])
    async def on_message(context: TurnContext, _state: TurnState) -> None:
        from agent import pending_approval

        decision = approval_decision(context.activity)
        text = ((context.activity.text or "") + attached_files(context.activity)).strip()
        if not text and decision is None:
            return
        # Reply through the streaming response: an informative update goes out at once, and the SDK repeats a
        # "working" notice on M365 Copilot, so a turn can take up to ~105 s instead of hitting Copilot's 45 s timeout.
        # Channels that don't stream get the final message as a normal reply.
        stream = context.streaming_response
        stream.queue_informative_update(progress_text(decision))
        reply = "Sorry, I couldn't complete that request. Please try again."
        try:
            token = await agent_app.auth.get_token(context, handler)
            reply = await answer(text, token.token if token else None, context, decision)
        except Exception as exc:  # noqa: BLE001
            logger.error("MAF-OBO turn failed: %s", exc, exc_info=True)
            reply = blocked_reply(exc)
        finally:
            conversation = context.activity.conversation
            await deliver(stream, reply, pending_approval(conversation_key(conversation.id if conversation else None)))

    @agent_app.error
    async def on_error(context: TurnContext, error: Exception) -> None:
        logger.error("Unhandled turn error: %s", error, exc_info=True)
        await context.send_activity("Sorry, something went wrong.")

    # The JWT validator reads the SDK configuration: audiences = the Bot app ID from the service connection.
    return agent_app, CloudAdapter(connection_manager=connections), sdk_config


def create_app() -> Application:
    agent_app, adapter, sdk_config = create_agent_app()

    @middleware
    async def bot_jwt(request: Request, handler):
        if request.path in _PUBLIC_PATHS:
            return await handler(request)
        return await jwt_authorization_middleware(request, handler)

    async def messages(request: Request) -> Response:
        return await start_agent_process(request, request.app["agent_app"], request.app["adapter"])

    async def health(_request: Request) -> Response:
        return json_response(
            {
                "status": "ok",
                "agent": settings.agent_name,
                "host_sdk": "microsoft-365-agents-sdk",
                "framework": "microsoft-agent-framework",
                "purview": settings.enable_purview,
                "a365_observability": settings.enable_a365_observability,
                "a365_observability_exporter": settings.enable_a365_observability_exporter,
                "blueprint_app_id_configured": bool(settings.blueprint_app_id),
                "agent_identity_app_id_configured": bool(settings.agent_identity_app_id),
                "managed_identity_configured": bool(settings.managed_identity_client_id),
            }
        )

    async def eval_invoke(request: Request) -> Response:
        body = await request.json()
        message = (body or {}).get("message") or ""
        if not message:
            return json_response({"error": "missing message"}, status=400)
        return json_response({"response": await answer(message, None)})

    app = Application(middlewares=[bot_jwt])
    app.router.add_post("/api/messages", messages)
    app.router.add_get("/api/health", health)
    if settings.enable_local_eval:
        app.router.add_post("/eval/invoke", eval_invoke)
    app["agent_configuration"] = sdk_config
    app["agent_app"] = agent_app
    app["adapter"] = adapter
    return app


def run() -> None:
    run_app(create_app(), host=settings.host, port=settings.port, handle_signals=True)

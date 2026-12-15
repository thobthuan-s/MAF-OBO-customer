"""Teams custom engine agent host on the Microsoft 365 Agents SDK.

Settings come from environment variables in the SDK's format (``CONNECTIONS__…``, ``AGENTAPPLICATION__…``); see
``.env.example``. The ``SSO`` user-authorization handler is bound to the Azure Bot OAuth connection: the SDK runs the
Teams SSO flow (OAuth card, ``signin/tokenExchange``, ``signin/verifyState``) and the route only runs once the user is
signed in. The token it returns has the Blueprint as audience and feeds the Agent ID OBO exchange.
"""

from __future__ import annotations

import logging
from os import environ
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from aiohttp.web import Application, Request, Response, json_response, run_app
from aiohttp.web_middlewares import middleware
from dotenv import load_dotenv
from microsoft_agents.activity import load_configuration_from_env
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


def is_content_filter_block(exc: BaseException | None) -> bool:
    """True when the model call (or something it caused) was stopped by the Azure OpenAI content filter."""

    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if "ContentFilter" in type(exc).__name__ or "content_filter" in str(exc):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


async def answer(message: str, user_assertion: str | None, context: TurnContext | None = None) -> str:
    from agent import run_turn

    activity = context.activity if context else None
    source = activity.conversation.id if activity and activity.conversation else None
    channel = str(activity.channel_id or "msteams") if activity else "local-eval"
    caller = activity.from_property if activity else None
    # Telemetry carries the Bot conversation ID so runtime spans can be joined to the channel's records;
    # the derived key only indexes in-memory session history.
    telemetry_conversation_id = source or conversation_key(None)
    with user_turn(user_assertion), turn_baggage(telemetry_conversation_id, user_assertion, channel, caller):
        reply = await run_turn(message, conversation_key(source), context)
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
        text = ((context.activity.text or "") + attached_files(context.activity)).strip()
        if not text:
            return
        token = await agent_app.auth.get_token(context, handler)
        try:
            reply = await answer(text, token.token if token else None, context)
        except Exception as exc:  # noqa: BLE001
            logger.error("MAF-OBO turn failed: %s", exc, exc_info=True)
            if is_content_filter_block(exc):
                reply = settings.content_filter_message
            else:
                reply = "Sorry, I couldn't complete that request. Please try again."
        await context.send_activity(reply)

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

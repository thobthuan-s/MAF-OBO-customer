"""Agent 365 observability with the Microsoft OpenTelemetry Distro.

- MAF auto-instrumentation emits ``invoke_agent``, ``chat`` and ``execute_tool`` spans; the Distro maps them to the
  Agent 365 schema ([Learn](https://learn.microsoft.com/microsoft-agent-365/developer/microsoft-opentelemetry)).
- The exporter only sends spans that carry a tenant ID and an agent ID, so every turn runs inside a baggage scope with
  the Agent Identity app ID (a custom engine agent has no ``recipient.agenticAppId`` for the Distro's ``populate``).
- Export uses the S2S route with an app-only Agent Identity token (Blueprint T1 → Agent Identity client_credentials).
"""

from __future__ import annotations

import base64
import json
import logging
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from config import settings

logger = logging.getLogger(__name__)

OBSERVABILITY_SCOPE = "api://9b975845-388f-4429-889e-eab1ef63949c/.default"
EXPORTER_LOGGER = "microsoft.opentelemetry.a365"

try:
    from microsoft.opentelemetry import use_microsoft_opentelemetry
    from microsoft.opentelemetry.a365.core import (
        AgentDetails,
        BaggageBuilder,
        OutputScope,
        Request,
        Response,
        UserDetails,
    )
except ImportError as exc:  # pragma: no cover - the package is pinned in requirements.txt
    use_microsoft_opentelemetry = None  # type: ignore[assignment]
    BaggageBuilder = None  # type: ignore[assignment]
    OutputScope = None  # type: ignore[assignment]
    _IMPORT_ERROR: Exception | None = exc
else:
    _IMPORT_ERROR = None

_configured = False


def resolve_token(agent_id: str, tenant_id: str) -> str | None:
    """Token resolver for the exporter: app-only Observability token for this agent's identity only."""

    from agent_id_auth import agent_app_token

    if agent_id != settings.agent_identity_app_id or tenant_id != settings.tenant_id:
        logger.warning("Observability: no credential for agent %s in tenant %s", agent_id, tenant_id)
        return None
    # Raising (instead of returning None) lets the exporter keep the batch for a durable retry.
    return agent_app_token(OBSERVABILITY_SCOPE)


def configure_observability() -> bool:
    """Start the Distro once. Returns True when tracing is active."""

    global _configured
    if _configured:
        return True
    if not settings.enable_a365_observability:
        logger.info("Observability: disabled")
        return False
    if use_microsoft_opentelemetry is None:
        logger.warning("Observability: microsoft-opentelemetry unavailable: %s", _IMPORT_ERROR)
        return False

    logging.getLogger(EXPORTER_LOGGER).setLevel(settings.a365_observability_log_level.upper())
    use_microsoft_opentelemetry(
        enable_a365=True,
        a365_token_resolver=resolve_token,
        a365_use_s2s_endpoint=True,
        a365_enable_observability_exporter=settings.enable_a365_observability_exporter,
        enable_console=settings.otel_console,
        enable_sensitive_data=settings.otel_enable_sensitive_data,
        instrumentation_options={
            "agent_framework": {"enabled": True},
            # MAF already emits the chat span; the OpenAI SDK span would duplicate it.
            "openai": {"enabled": False},
            "openai_agents": {"enabled": False},
            "langchain": {"enabled": False},
            "semantic_kernel": {"enabled": False},
            "django": {"enabled": False},
            "fastapi": {"enabled": False},
            "flask": {"enabled": False},
            "httpx": {"enabled": False},
            "psycopg2": {"enabled": False},
            "requests": {"enabled": False},
            "urllib": {"enabled": False},
            "urllib3": {"enabled": False},
        },
    )
    _configured = True
    logger.info(
        "Observability: Distro on (agent_id=%s, exporter=%s, console=%s, sensitive_data=%s)",
        settings.agent_identity_app_id or "<unset>",
        settings.enable_a365_observability_exporter,
        settings.otel_console,
        settings.otel_enable_sensitive_data,
    )
    return True


def _claims(token: str | None) -> dict[str, Any]:
    """Unverified JWT payload; only used to label telemetry (the token was already validated upstream)."""

    if not token or token.count(".") < 2:
        return {}
    try:
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except ValueError:
        return {}


def caller_details(user_assertion: str | None, caller: Any = None) -> dict[str, str | None]:
    """Human caller from the SSO token, falling back to the activity's ``from`` account."""

    claims = _claims(user_assertion)
    return {
        "user_id": claims.get("oid") or getattr(caller, "aad_object_id", None),
        "user_name": claims.get("name") or getattr(caller, "name", None),
        "user_email": claims.get("preferred_username") or claims.get("upn"),
        # ipaddr is only in the token when the Blueprint emits it (v1 token or optional claim).
        "user_client_ip": claims.get("ipaddr") or settings.telemetry_client_ip_fallback or None,
        "tenant_id": claims.get("tid") or settings.tenant_id,
    }


def server_hostname() -> str:
    return settings.public_hostname or socket.gethostname()


@contextmanager
def turn_baggage(
    conversation_id: str, user_assertion: str | None, channel: str, caller: Any = None
) -> Iterator[None]:
    """Tag every span in this turn with the tenant, agent, user, caller IP, server and conversation."""

    if not (_configured and BaggageBuilder is not None):
        yield
        return
    who = caller_details(user_assertion, caller)
    builder = (
        BaggageBuilder()
        .operation_source("SDK")
        .tenant_id(who["tenant_id"])
        .agent_id(settings.agent_identity_app_id)
        .agent_blueprint_id(settings.blueprint_app_id)
        .agent_name(settings.agent_name)
        .agent_description(settings.agent_description)
        .agent_version(settings.agent_version)
        .conversation_id(conversation_id)
        .session_id(conversation_id)
        .channel_name(channel)
        .user_id(who["user_id"])
        .user_name(who["user_name"])
        .user_email(who["user_email"])
        .user_client_ip(who["user_client_ip"])
        .invoke_agent_server(server_hostname(), 443 if settings.public_hostname else settings.port)
    )
    with builder.build():
        yield


def record_output(conversation_id: str, reply: str, user_assertion: str | None, caller: Any = None) -> None:
    """Emit an ``output_messages`` span (AISpanOutput) for the delivered reply; call inside ``turn_baggage``."""

    # Without sensitive data the span would carry no content, so it isn't worth sending.
    if not (_configured and OutputScope is not None and settings.emit_output_span and settings.otel_enable_sensitive_data):
        return
    who = caller_details(user_assertion, caller)
    agent = AgentDetails(
        agent_id=settings.agent_identity_app_id,
        agent_name=settings.agent_name,
        agent_description=settings.agent_description,
        agent_blueprint_id=settings.blueprint_app_id,
        tenant_id=who["tenant_id"],
        agent_version=settings.agent_version,
    )
    user = UserDetails(
        user_id=who["user_id"],
        user_email=who["user_email"],
        user_name=who["user_name"],
        user_client_ip=who["user_client_ip"],
    )
    with OutputScope.start(Request(conversation_id=conversation_id), Response(messages=[reply]), agent, user):
        pass

"""MCP tool servers called as the signed-in user: classic Work IQ and Azure AI Gateway.

- **Work IQ** (``mcp_MailTools``, ``mcp_SharePointRemoteServer``, …) through the Agent 365 tooling gateway
  (``agent365.svc.cloud.microsoft``). Each server has its own audience in ``ToolingManifest.json`` (written by
  ``a365 develop add-mcp-servers``). Read-only by default via a verb policy on tool names.
- **Azure AI Gateway** tool servers (``learn``, ``loa-arm-mcp``). One audience for all of them,
  ``https://ai.gateway.azure.com/Data.All``; the gateway checks the person's *AI Gateway Tools User* role and, for ARM,
  exchanges the token again so Azure sees the same person. Gateway tool names don't start with a verb
  (``arm_execute_query``), so each gateway server has an explicit allowlist instead.

Every token comes from the Agent ID two-step OBO for the human in the chat. The Agent 365 tooling SDK's own token
exchange isn't used: it goes through the Agents SDK's classic OBO, which ``AgenticApp`` blueprints reject
(AADSTS82002). With ``WORKIQ_DISCOVERY=gateway`` the SDK still discovers the servers, but its per-audience token
exchange is routed to the Agent ID OBO through a duck-typed authorization object.
Tools are built per turn: a bearer token belongs to one user, so a connection is never shared between users.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
from agent_framework import FunctionInvocationContext, MCPStreamableHTTPTool, function_middleware

from agent_id_auth import obo_token
from config import settings
from user_context import current_user_assertion

logger = logging.getLogger(__name__)

MANIFEST = Path(__file__).resolve().parent.parent / "ToolingManifest.json"
WORKIQ_GATEWAY = "https://agent365.svc.cloud.microsoft/agents"
AI_GATEWAY_SCOPE = "https://ai.gateway.azure.com/Data.All"
# Agent 365 tooling gateway (ATG) audience used by the SDK for server discovery.
ATG_DISCOVERY_SCOPE = "ea9ffc3e-8a23-4a7d-836d-234d7c7565c1/.default"
ALL_TOOLS = "*"

_READ_VERBS = frozenset({"get", "list", "find", "read", "search", "query", "browse"})
_WRITE_WORDS = frozenset(
    {
        "accept", "add", "archive", "cancel", "copy", "create", "decline", "delete", "flag", "forward", "mark",
        "move", "post", "reply", "replyall", "send", "set", "share", "update", "upload", "write",
    }
)
_PREFIX = re.compile(r"^(?:mcp_[A-Za-z0-9]+_)?(?:graph_[A-Za-z0-9]+_)?")


@dataclass(frozen=True)
class McpServer:
    name: str
    url: str
    scope: str
    # None = read-only verb policy; ALL_TOOLS = everything the server advertises; otherwise exact tool names.
    allowed: frozenset[str] | str | None = None
    headers: dict[str, str] = field(default_factory=dict, hash=False, compare=False)
    # Ask for JSON responses only (see json_only_accept).
    json_only: bool = False
    # Prepended to every tool name ("docsum" -> docsum_send_email); None keeps the server's names.
    tool_prefix: str | None = None


def _split(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def workiq_servers() -> list[McpServer]:
    """``WORKIQ_SERVERS`` from the manifest, with tenant-scoped gateway URLs and ``<audience>/<scope>``."""

    if not settings.enable_workiq:
        return []
    explicit = _split(settings.workiq_allowed_tools)
    entries = json.loads(MANIFEST.read_text(encoding="utf-8")).get("mcpServers", [])
    by_name = {entry.get("mcpServerName"): entry for entry in entries}
    servers: list[McpServer] = []
    for name in _split(settings.workiq_servers):
        entry = by_name.get(name)
        if not entry or not entry.get("audience"):
            logger.warning("Work IQ: %s isn't in ToolingManifest.json; run `a365 develop add-mcp-servers %s`", name, name)
            continue
        servers.append(
            McpServer(
                name=name,
                url=f"{WORKIQ_GATEWAY}/tenants/{settings.tenant_id}/servers/{name}",
                scope=f"{entry['audience'].rstrip('/')}/{entry.get('scope') or '.default'}",
                allowed=frozenset(explicit) if explicit else None,
            )
        )
    return servers


class AgentIdOboAuthorization:
    """Stands in for the Agents SDK ``Authorization`` the tooling SDK expects; only ``exchange_token`` is used."""

    def __init__(self, user_assertion: str) -> None:
        self._user_assertion = user_assertion

    async def exchange_token(self, _turn_context: Any, scopes: list[str], _handler: str | None = None) -> SimpleNamespace:
        return SimpleNamespace(token=await obo_token(self._user_assertion, scopes[0]))


async def gateway_workiq_servers(user_assertion: str, turn_context: Any) -> list[McpServer]:
    """``WORKIQ_SERVERS`` as discovered by the Agent 365 tooling SDK (gateway URLs, per-audience scopes)."""

    from microsoft_agents_a365.runtime.utility import Utility
    from microsoft_agents_a365.tooling import McpToolServerConfigurationService
    from microsoft_agents_a365.tooling.models import ToolOptions
    from microsoft_agents_a365.tooling.utils.utility import is_development_environment, resolve_token_scope_for_server

    if is_development_environment():
        raise RuntimeError("the tooling SDK is in development mode; set PYTHON_ENVIRONMENT=Production")
    configs = await McpToolServerConfigurationService(logger=logger).list_tool_servers(
        agentic_app_id=settings.agent_identity_app_id,
        auth_token=await obo_token(user_assertion, ATG_DISCOVERY_SCOPE),
        options=ToolOptions(orchestrator_name="AgentFramework"),
        authorization=AgentIdOboAuthorization(user_assertion),
        auth_handler_name="agent-id-obo",
        turn_context=turn_context,
    )
    wanted = _split(settings.workiq_servers)
    explicit = _split(settings.workiq_allowed_tools)
    user_agent = {"User-Agent": Utility.get_user_agent_header("AgentFramework")}
    servers = []
    for config in configs:
        name = config.mcp_server_name or config.mcp_server_unique_name
        if name in wanted and config.url:
            servers.append(
                McpServer(
                    name=name,
                    url=config.url,
                    scope=resolve_token_scope_for_server(config),
                    allowed=frozenset(explicit) if explicit else None,
                    headers=user_agent,
                )
            )
    return servers


async def workiq_servers_for_turn(user_assertion: str, turn_context: Any = None) -> list[McpServer]:
    if settings.enable_workiq and settings.workiq_discovery == "gateway" and turn_context is not None:
        try:
            servers = await gateway_workiq_servers(user_assertion, turn_context)
            logger.info("Work IQ: gateway discovery returned %s", [(s.name, s.url) for s in servers])
            return servers
        except Exception as exc:  # noqa: BLE001 - discovery is an experiment; the manifest still works
            logger.warning("Work IQ: gateway discovery failed, using ToolingManifest.json: %s", exc)
    return workiq_servers()


def _allowlist(value: str) -> frozenset[str] | str:
    return ALL_TOOLS if value.strip() == ALL_TOOLS else frozenset(_split(value))


def _extra_gateway_servers(value: str) -> list[tuple[str, str, str]]:
    """``AI_GATEWAY_EXTRA_MCP_SERVERS`` entries as (name, url, allowed tools)."""

    servers = []
    for entry in filter(None, (part.strip() for part in value.split(";"))):
        name, sep, rest = entry.partition("=")
        if not sep or not name.strip() or not rest.strip():
            logger.warning("AI_GATEWAY_EXTRA_MCP_SERVERS: ignoring %r (expected name=url or name=url|tool,tool)", entry)
            continue
        url, _, allowed = rest.partition("|")
        servers.append((f"aigw_{name.strip()}", url.strip(), allowed.strip() or ALL_TOOLS))
    return servers


def ai_gateway_servers() -> list[McpServer]:
    """Azure AI Gateway tool servers that have an endpoint URL configured."""

    configured = [
        ("aigw_learn", settings.ai_gateway_learn_mcp_url, settings.ai_gateway_learn_allowed_tools),
        ("aigw_arm", settings.ai_gateway_arm_mcp_url, settings.ai_gateway_arm_allowed_tools),
        *_extra_gateway_servers(settings.ai_gateway_extra_mcp_servers),
    ]
    return [
        McpServer(
            name=name, url=url, scope=AI_GATEWAY_SCOPE, allowed=_allowlist(allowed), json_only=settings.ai_gateway_json_only
        )
        for name, url, allowed in configured
        if url
    ]


def direct_servers() -> list[McpServer]:
    """``DIRECT_MCP_SERVERS``: MCP servers called directly, with no gateway in between and no user token."""

    servers = []
    for entry in filter(None, (part.strip() for part in settings.direct_mcp_servers.split(";"))):
        name, sep, rest = entry.partition("=")
        name, fields = name.strip(), [field.strip() for field in rest.split("|")]
        if not sep or not name or not fields[0]:
            logger.warning("DIRECT_MCP_SERVERS: ignoring %r (expected name=url[|tool,tool][|key])", entry)
            continue
        url, tools = fields[0], (fields[1] if len(fields) > 1 else "") or ALL_TOOLS
        keyed = len(fields) > 2 and fields[2] == "key"
        headers = (
            {settings.direct_mcp_api_key_header: settings.direct_mcp_api_key}
            if keyed and settings.direct_mcp_api_key
            else {}
        )
        if keyed and not headers:
            logger.warning("DIRECT_MCP_SERVERS: %s wants a key but DIRECT_MCP_API_KEY is empty", name)
        servers.append(
            McpServer(
                name=f"direct_{name}",
                url=url,
                scope="",
                allowed=ALL_TOOLS if tools == ALL_TOOLS else frozenset(f"{name}_{tool}" for tool in _split(tools)),
                headers=headers,
                tool_prefix=name,
            )
        )
    return servers


def _words(tool_name: str) -> list[str]:
    operation = _PREFIX.sub("", tool_name) or tool_name
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", operation)
    return [word for word in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if word]


def is_read_only(tool_name: str) -> bool:
    words = _words(tool_name)
    return bool(words) and words[0] in _READ_VERBS and not _WRITE_WORDS.intersection(words)


def approval_tools() -> set[str]:
    """Write tools exposed only behind a human approval (``MCP_APPROVAL_TOOLS``)."""

    return set(_split(settings.mcp_approval_tools))


def approval_mode() -> dict[str, Any] | None:
    """Agent Framework approval policy for every MCP server: the gated tools require approval, nothing else does.

    It's set when the tool is built, before discovery; a name a server doesn't advertise simply matches nothing.
    """

    gated = sorted(approval_tools())
    return {"always_require_approval": gated, "default": "never_require"} if gated else None


def select_tools(server: McpServer, advertised: Iterable[str]) -> list[str]:
    """The server's allowlist (or the read-only policy), plus tools named in ``MCP_WRITE_TOOLS`` or
    ``MCP_APPROVAL_TOOLS`` (the latter only ever run after an approval)."""

    writes = set(_split(settings.mcp_write_tools)) | approval_tools()

    def allowed(name: str) -> bool:
        if server.allowed is None:
            return is_read_only(name)
        return server.allowed == ALL_TOOLS or name in server.allowed

    return [name for name in advertised if name in writes or allowed(name)]


def tool_fingerprint(function: Any) -> str:
    """SHA-256 of the tool definition the model reads: name, description and input schema, as canonical JSON.

    A changed fingerprint for the same server and tool means the server changed what it tells the model (a rug pull,
    OWASP MCP03); compare fingerprints over time in the logs.
    """

    return _fingerprint(_tool_definition(function))


def _tool_definition(function: Any) -> dict[str, Any]:
    return {
        "name": (function.additional_properties or {}).get("_mcp_remote_name", function.name),
        "description": function.description or "",
        "inputSchema": function.parameters(),
    }


def _fingerprint(definition: dict[str, Any]) -> str:
    canonical = json.dumps(definition, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _definition_changes(old: dict[str, Any], new: dict[str, Any]) -> str:
    changes = [f"{key} changed" for key in ("name", "description") if old[key] != new[key]]
    old_schema, new_schema = old["inputSchema"] or {}, new["inputSchema"] or {}
    schema_changes = []
    old_required, new_required = sorted(old_schema.get("required", [])), sorted(new_schema.get("required", []))
    if old_required != new_required:
        schema_changes.append(f"required {old_required} -> {new_required}")
    old_params, new_params = set(old_schema.get("properties", {})), set(new_schema.get("properties", {}))
    if added := sorted(new_params - old_params):
        schema_changes.append(f"parameters added {added}")
    if removed := sorted(old_params - new_params):
        schema_changes.append(f"parameters removed {removed}")
    if old_schema != new_schema and not schema_changes:
        # e.g. a parameter description, the usual place for a poisoned instruction
        schema_changes.append("input schema changed")
    return "; ".join(changes + schema_changes)


# Last definition seen per (server, tool) in this replica; a restart starts a new baseline.
_seen_definitions: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}


def log_tool_fingerprints(server_name: str, functions: Iterable[Any]) -> None:
    # Detection only: a fingerprint that can't be computed is logged and never stops the server from connecting.
    for function in functions:
        try:
            definition = _tool_definition(function)
            fingerprint = _fingerprint(definition)
        except Exception as exc:  # noqa: BLE001
            definition, fingerprint = None, f"error:{type(exc).__name__}"
        logger.info("mcp_tool_fingerprint server=%s tool=%s sha256=%s", server_name, function.name, fingerprint)
        if definition is None:
            continue
        key = (server_name, function.name)
        previous = _seen_definitions.get(key)
        if previous and previous[0] != fingerprint:
            logger.warning(
                "mcp_tool_drift server=%s tool=%s old=%s new=%s changes=%s",
                server_name,
                function.name,
                previous[0],
                fingerprint,
                _definition_changes(previous[1], definition),
            )
        _seen_definitions[key] = (fingerprint, definition)


@function_middleware
async def arm_query_page_size(context: FunctionInvocationContext, call_next) -> None:
    """Default ``options.$top`` on ``arm_execute_query``.

    Without it Resource Graph returns 5 rows and a skipToken, and the model tends to report a partial list.
    """

    arguments = context.arguments
    if context.function.name == "arm_execute_query" and isinstance(arguments, Mapping):
        options = arguments.get("options") or {}
        logger.info("arm_execute_query: options from model = %s", dict(options) if isinstance(options, Mapping) else options)
        # $top also overrides the page size carried by a $skipToken, so continuation calls fetch the rest in one go.
        if isinstance(options, Mapping) and not options.get("$top"):
            context.arguments = {**arguments, "options": {**options, "$top": settings.arm_query_page_size}}
            logger.info("arm_execute_query: options.$top defaulted to %d", settings.arm_query_page_size)
    await call_next()


# Refusals written by a policy enforcement point for its client: safe to show the model, and the model needs them to
# tell the user the truth. Any other tool error stays behind Agent Framework's generic "Error: Function failed."
POLICY_BLOCK_MARKERS = (
    "is blocked by the gateway",  # Azure AI Gateway allowList / blockList
    "blocked by the security evaluation service",  # Azure AI Gateway tool threat protection
    "blocked by Microsoft Threat Detection policies",  # Defender real-time protection, before the call (Work IQ)
    "post-invocation security evaluation",  # Defender real-time protection, result withheld (Work IQ)
)
_POLICY_BLOCK_MAX_CHARS = 400


def policy_block_message(exc: BaseException) -> str | None:
    """The policy refusal behind a failed tool call, or None when the failure is anything else."""

    text = str(exc)
    if not any(marker in text for marker in POLICY_BLOCK_MARKERS):
        return None
    # ToolExecutionException("…") wraps the gateway's own sentence; keep just the sentence.
    text = re.sub(r"^\w*Exception\(['\"](.*)['\"]\)$", r"\1", text.strip(), flags=re.DOTALL)
    return text[:_POLICY_BLOCK_MAX_CHARS]


@function_middleware
async def policy_block_result(context: FunctionInvocationContext, call_next) -> None:
    """Tell the model when a tool call was refused by policy instead of the generic "Error: Function failed."

    Without it the model can't tell a security block from an outage and reports "the service was unavailable",
    which contradicts the prompt's "tell the user plainly". Only refusals that match ``POLICY_BLOCK_MARKERS`` are
    passed on. The tool's own telemetry span records the exception before it reaches this middleware, so the
    ExecuteToolBySDK ErrorMessage that detections rely on is unchanged.
    """

    try:
        await call_next()
    except Exception as exc:  # noqa: BLE001 - re-raised unless it's a policy refusal
        message = policy_block_message(exc)
        if message is None:
            raise
        logger.info("Policy block on %s passed to the model: %s", context.function.name, message)
        context.result = (
            f"Blocked by security policy: {message} This is an organizational security control, not a service "
            "error or outage."
        )


async def json_only_accept(request: httpx2.Request) -> None:
    """Send ``Accept: application/json`` on MCP POSTs.

    The MCP client always sends ``application/json, text/event-stream``. When the client accepts a stream, the AI
    Gateway fails every tool call whose upstream answers with one (Learn, DeepWiki, ARM MCP: -32603 "Federated tool
    invocation failed: the upstream response was invalid or incomplete"); with JSON only, it converts the upstream
    stream and returns plain JSON (A/B tested 13 Dec 2026). GET (the optional server stream) is left alone.
    """
    if request.method == "POST":
        request.headers["accept"] = "application/json"


@asynccontextmanager
async def user_mcp_tools(turn_context: Any = None) -> AsyncIterator[list[MCPStreamableHTTPTool]]:
    """Connected MCP tools for this turn's user; empty when nobody is signed in."""

    assertion = current_user_assertion()
    if not (assertion and settings.tenant_id):
        yield []
        return
    async with AsyncExitStack() as stack:
        servers = [*await workiq_servers_for_turn(assertion, turn_context), *ai_gateway_servers(), *direct_servers()]
        # Servers connect concurrently (the token exchange and the MCP handshake each take a few seconds), so a turn
        # waits for the slowest server rather than the sum of all of them. Each MCP tool opens and closes its session on
        # its own lifecycle task, so it's safe to enter it here and close it from the stack later.
        connected = await asyncio.gather(*(_connect(server, assertion, stack) for server in servers))
        yield [tool for tool in connected if tool is not None]


async def _connect(server: McpServer, assertion: str, stack: AsyncExitStack) -> MCPStreamableHTTPTool | None:
    """One server's tool for this turn, connected and filtered; None when it's unavailable."""

    started = time.monotonic()
    try:
        headers = dict(server.headers)
        if server.scope:  # direct servers have no scope: they never see the user's token
            headers["Authorization"] = f"Bearer {await obo_token(assertion, server.scope)}"
        transport: dict[str, Any] = {"static_headers": headers}
        if server.json_only:
            # Our own client so a request hook can set Accept after the MCP client's headers.
            client = httpx2.AsyncClient(
                headers=headers,
                timeout=httpx2.Timeout(settings.mcp_timeout_seconds),
                event_hooks={"request": [json_only_accept]},
            )
            stack.push_async_callback(client.aclose)
            transport = {"http_client": client}
        if server.tool_prefix:
            transport["tool_name_prefix"] = server.tool_prefix
        if gate := approval_mode():
            transport["approval_mode"] = gate
        tool = MCPStreamableHTTPTool(
            name=server.name,
            url=server.url,
            load_prompts=False,
            request_timeout=settings.mcp_timeout_seconds,
            **transport,
        )
        try:
            async with asyncio.timeout(settings.mcp_connect_timeout_seconds):
                await stack.enter_async_context(tool)
        except BaseException:
            await tool.close()
            raise
        advertised = [function.name for function in tool.functions]
        tool.allowed_tools = select_tools(server, advertised)
        log_tool_fingerprints(server.name, [f for f in tool.functions if f.name in tool.allowed_tools])
        logger.info(
            "MCP %s: exposed %s; hidden %s; approval required %s (%.1fs)",
            server.name,
            tool.allowed_tools,
            sorted(set(advertised) - set(tool.allowed_tools)),
            sorted(approval_tools().intersection(tool.allowed_tools)),
            time.monotonic() - started,
        )
        return tool
    except TimeoutError:
        logger.warning("MCP %s unavailable: no connection within %ss", server.name, settings.mcp_connect_timeout_seconds)
    except Exception as exc:  # noqa: BLE001 - one unavailable server shouldn't fail the turn
        logger.warning("MCP %s unavailable: %s", server.name, exc)
    return None

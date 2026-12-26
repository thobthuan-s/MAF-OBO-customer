"""Validated configuration for MAF-OBO, from environment variables and an optional .env.local file."""

from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env.local", extra="ignore")

    host: str = "0.0.0.0"
    port: int = 8080
    log_level: str = "INFO"
    agent_name: str = "MAF-OBO"

    # --- Azure OpenAI (keyless: the managed identity needs Cognitive Services OpenAI User) ---
    azure_openai_endpoint: str = ""
    azure_openai_deployment: str = "gpt-4o-mini"
    # "responses" = Responses API (store=false, history stays in the agent). GPT-5.6 and later reject reasoning together
    # with function tools on Chat Completions, so they need it. "chat_completions" = Chat Completions API.
    azure_openai_api: Literal["responses", "chat_completions"] = "responses"
    # Chat Completions only; the Responses client uses its own default.
    azure_openai_api_version: str = "2025-04-01-preview"
    # "medium" lets the model plan multi-step tool use; GPT-5.x does no reasoning on Chat Completions unless asked.
    # Empty = don't send (required for models without the parameter, such as gpt-4o-mini). none, low, medium, high.
    model_reasoning_effort: str = ""
    # Upper bound, in estimated tokens, on the conversation sent with each model call. Older tool calls are dropped
    # whole first, then the oldest messages. 0 = send the whole history.
    history_token_budget: int = 32000
    # Newest tool-call groups kept (the current turn's paging needs them); older ones are dropped.
    history_keep_tool_results: int = 4
    # Most recent non-system message groups kept when the budget still isn't met.
    history_keep_groups: int = 20

    # --- Entra Agent ID (Blueprint + Agent Identity; no agent user) ---
    tenant_id: str = ""
    blueprint_app_id: str = ""
    agent_identity_app_id: str = ""
    # User-assigned managed identity that the Blueprint trusts as a federated credential.
    managed_identity_client_id: str = Field(
        default="", validation_alias=AliasChoices("MANAGED_IDENTITY_CLIENT_ID", "AZURE_CLIENT_ID")
    )
    # Local development only; in Azure the Blueprint trusts the managed identity instead.
    blueprint_secret: str = ""

    # --- Teams SSO: Agents SDK auth handler bound to the Azure Bot OAuth connection ---
    sso_auth_handler: str = "SSO"

    # --- Microsoft Purview (MAF chat middleware, evaluated as the signed-in user) ---
    enable_purview: bool = True
    # Send each conversation message to Purview once (purview_delta.py) instead of re-sending the whole history on every
    # model call. false = stock PurviewChatPolicyMiddleware.
    purview_new_messages_only: bool = True
    purview_app_name: str = "MAF-OBO"
    purview_app_version: str = "1.0"
    purview_blocked_prompt_message: str = "This request was blocked by Microsoft Purview policy."
    purview_blocked_response_message: str = "The response was blocked by Microsoft Purview policy."

    # --- Agent 365 observability (Microsoft OpenTelemetry Distro) ---
    enable_a365_observability: bool = True
    # Send spans to Agent 365 (S2S route, Agent Identity app-only token). False = build spans but don't export.
    enable_a365_observability_exporter: bool = False
    # Print spans to stdout (ACA log stream) — for testing; noisy.
    otel_console: bool = False
    # Record prompts, tool arguments/results and replies on MAF spans (visible in Agent 365 / Defender / Purview).
    otel_enable_sensitive_data: bool = False
    # DEBUG shows "Exporting N spans to endpoint …" and "HTTP 200 success. Correlation ID …" in the logs.
    a365_observability_log_level: str = "INFO"
    agent_description: str = "MAF-OBO news and profile assistant acting on behalf of the signed-in user"
    agent_version: str = "1.1.0"
    # Public host name of this agent (server.address on invoke_agent); Azure Container Apps sets CONTAINER_APP_HOSTNAME.
    public_hostname: str = Field(default="", validation_alias=AliasChoices("PUBLIC_HOSTNAME", "CONTAINER_APP_HOSTNAME"))
    # client.address when the user's token has no ipaddr claim (Learn suggests a stable placeholder such as 0.0.0.0).
    telemetry_client_ip_fallback: str = ""
    # Extra output_messages span per turn (AISpanOutput in Defender), in addition to the reply on invoke_agent.
    emit_output_span: bool = True
    content_filter_message: str = "Your request was blocked by the content safety policy, so I can't answer it."
    # The model provider's own cybersecurity classifier (HTTP 400 "flagged for possible cybersecurity risk").
    cyber_risk_message: str = (
        "Your request was flagged by the model provider's cybersecurity safety check, so I can't help with it."
    )

    # --- Agent 365 real-time threat protection: send the user message + recent history each turn ---
    enable_rtp_chat_history: bool = True
    rtp_chat_history_max_messages: int = 20
    rtp_timeout_seconds: float = 5.0

    # --- Classic Work IQ MCP servers (mcp_*) through the Agent 365 tooling gateway, as the signed-in user ---
    enable_workiq: bool = True
    # Servers from ToolingManifest.json to connect each turn (comma separated mcpServerName values).
    workiq_servers: str = "mcp_MailTools,mcp_SharePointRemoteServer"
    # Exact Work IQ tool names to expose instead of the read-only name policy (comma separated; empty = policy).
    workiq_allowed_tools: str = ""
    # "manifest": tenant-scoped URLs built from ToolingManifest.json. "gateway": discover URLs with the Agent 365
    # tooling SDK (GET /agents/v2/{agent}/mcpServers; needs PYTHON_ENVIRONMENT=Production), manifest on failure.
    workiq_discovery: Literal["manifest", "gateway"] = "manifest"

    # --- Azure AI Gateway tool servers, as the signed-in user (scope https://ai.gateway.azure.com/Data.All) ---
    # Endpoint URLs from AI Gateway → MCP servers → server → Overview; empty = not connected.
    ai_gateway_learn_mcp_url: str = ""
    ai_gateway_arm_mcp_url: str = ""
    # "*" = every tool the gateway publishes for that server; otherwise exact names (comma separated).
    ai_gateway_learn_allowed_tools: str = "*"
    ai_gateway_arm_allowed_tools: str = "arm_execute_query,arm_validate_query,arm_get_resource"
    # More AI Gateway tool servers, ";"-separated "name=url" or "name=url|tool,tool" (no "|" = every published tool).
    ai_gateway_extra_mcp_servers: str = ""

    # --- MCP servers called directly, without any gateway (test servers; no threat protection, no user token) ---
    # ";"-separated "name=url[|tool,tool][|key]". The name prefixes every tool ("docsum" -> docsum_send_email);
    # tools default to all; "key" sends DIRECT_MCP_API_KEY in the DIRECT_MCP_API_KEY_HEADER header.
    direct_mcp_servers: str = ""
    direct_mcp_api_key: str = ""
    direct_mcp_api_key_header: str = "x-api-key"
    # Send Accept: application/json to the AI Gateway. With the MCP default (JSON or event stream) the gateway fails
    # tool calls whose upstream streams (Learn, DeepWiki, ARM MCP); with JSON only it converts them. false = MCP default.
    ai_gateway_json_only: bool = True
    # Rows per arm_execute_query call when the model doesn't set options.$top (Resource Graph's default page is 5, and a
    # $skipToken alone keeps the page size it was issued with).
    arm_query_page_size: int = 1000

    # Exact write tool names to expose on any MCP server (for example Work IQ send-mail for the Defender demo).
    mcp_write_tools: str = ""
    # Exact write tool names to expose only behind a human approval (default: SharePoint createSmallTextFile; "none" or
    # any name no server advertises turns it off). The
    # model can call them, but each call waits for an approval card bound to that call and its arguments; the host,
    # not the model, matches the decision to the call. Keep every sibling write tool hidden, or the model can go around
    # the gate.
    mcp_approval_tools: str = "createSmallTextFile"
    # Minutes an approval stays open; an expired or superseded one is settled as rejected.
    approval_timeout_minutes: int = 15
    mcp_timeout_seconds: int = 60
    # Cap on connecting to one MCP server at the start of a turn (servers connect one after another, and the MCP
    # client's own connect timeout is mcp_timeout_seconds plus a recovery attempt). A server that misses it is skipped.
    mcp_connect_timeout_seconds: float = 15.0

    # --- News tool (public RSS/Atom feeds, comma separated) ---
    news_feeds: str = (
        "https://www.microsoft.com/en-us/security/blog/feed/,"
        "https://azure.microsoft.com/en-us/blog/feed/"
    )
    news_timeout_seconds: float = 15.0
    news_max_items: int = 8

    # Anonymous /eval/invoke for local testing only; never enable in Azure.
    enable_local_eval: bool = False


settings = Settings()

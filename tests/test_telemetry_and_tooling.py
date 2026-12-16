from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from tests.conftest import AGENT_IDENTITY, TENANT, fake_jwt

USER_OID = "88888888-8888-8888-8888-888888888888"


@pytest.fixture
def spans():
    from opentelemetry import trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    import observability

    assert observability.configure_observability()
    exporter = InMemorySpanExporter()
    trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


def test_turn_baggage_adds_client_ip_server_version_and_falls_back_to_the_activity_caller(monkeypatch, spans) -> None:
    from opentelemetry import trace

    import observability
    from config import settings

    monkeypatch.setattr(settings, "public_hostname", "maf-obo.example.io")
    user = fake_jwt(tid=TENANT, ipaddr="203.0.113.7")  # no oid/name in the token
    caller = SimpleNamespace(aad_object_id=USER_OID, name="Bob")
    with observability.turn_baggage("a:raw-bot-conversation", user, "msteams:COPILOT", caller):
        with trace.get_tracer("t").start_as_current_span("invoke_agent MAF-OBO", attributes={"gen_ai.operation.name": "invoke_agent"}):
            pass

    attributes = spans.get_finished_spans()[-1].attributes
    assert attributes["client.address"] == "203.0.113.7"
    assert attributes["server.address"] == "maf-obo.example.io" and "server.port" not in attributes
    assert attributes["user.id"] == USER_OID and attributes["user.name"] == "Bob"
    assert attributes["gen_ai.agent.version"] == settings.agent_version
    assert attributes["gen_ai.conversation.id"] == attributes["microsoft.session.id"] == "a:raw-bot-conversation"
    assert attributes["microsoft.channel.name"] == "msteams:COPILOT"


def test_client_ip_uses_the_configured_fallback_and_drops_invalid_values(monkeypatch) -> None:
    import observability
    from config import settings

    assert observability.caller_details(fake_jwt(oid=USER_OID))["user_client_ip"] is None
    monkeypatch.setattr(settings, "telemetry_client_ip_fallback", "0.0.0.0")
    assert observability.caller_details(fake_jwt(oid=USER_OID))["user_client_ip"] == "0.0.0.0"
    assert observability.caller_details(fake_jwt(oid=USER_OID, ipaddr="198.51.100.1"))["user_client_ip"] == "198.51.100.1"


def test_output_span_carries_the_reply_and_conversation_only_with_sensitive_data(monkeypatch, spans) -> None:
    from microsoft.opentelemetry.a365.core.exporters.utils import filter_and_partition_by_identity

    import observability
    from config import settings

    user = fake_jwt(oid=USER_OID, tid=TENANT)
    monkeypatch.setattr(settings, "otel_enable_sensitive_data", False)
    with observability.turn_baggage("a:raw", user, "msteams"):
        observability.record_output("a:raw", "the reply", user)
    assert not [s for s in spans.get_finished_spans() if s.attributes.get("gen_ai.operation.name") == "output_messages"]

    monkeypatch.setattr(settings, "otel_enable_sensitive_data", True)
    with observability.turn_baggage("a:raw", user, "msteams"):
        observability.record_output("a:raw", "the reply", user)
    output = [s for s in spans.get_finished_spans() if s.attributes.get("gen_ai.operation.name") == "output_messages"]
    assert len(output) == 1
    attributes = output[0].attributes
    assert attributes["gen_ai.conversation.id"] == "a:raw" and attributes["user.id"] == USER_OID
    assert "the reply" in attributes["gen_ai.output.messages"]
    assert list(filter_and_partition_by_identity(output)) == [(TENANT, AGENT_IDENTITY)]


@pytest.mark.asyncio
async def test_answer_uses_the_bot_conversation_id_for_telemetry_and_a_hashed_key_for_history(monkeypatch) -> None:
    import agent
    import host

    seen: dict = {}

    @contextmanager
    def fake_baggage(conversation_id, _assertion, channel, caller=None):
        seen["baggage"] = (conversation_id, channel, caller)
        yield

    async def fake_run_turn(_message, key, context, requester=None):
        import user_context

        seen["run"] = (key, context)
        seen["requester"] = requester
        seen["purview_conversation"] = user_context.current_conversation_id()
        return "hi"

    monkeypatch.setattr(host, "turn_baggage", fake_baggage)
    monkeypatch.setattr(host, "record_output", lambda *args: seen.setdefault("output", args))
    monkeypatch.setattr(agent, "run_turn", fake_run_turn)
    from microsoft_agents.activity import Activity, ChannelAccount, ConversationAccount

    caller = ChannelAccount(id="29:user", aad_object_id=USER_OID)
    # A real SDK Activity, so attribute names (from_property, not from_) are checked against the model.
    context = SimpleNamespace(
        activity=Activity(
            type="message",
            conversation=ConversationAccount(id="a:raw"),
            channel_id="msteams:COPILOT",
            from_property=caller,
        )
    )

    assert await host.answer("hello", "sso-token", context) == "hi"
    assert seen["baggage"] == ("a:raw", "msteams:COPILOT", caller)
    assert seen["run"] == (host.conversation_key("a:raw"), context)
    assert seen["purview_conversation"] == "a:raw", "Purview gets the Bot conversation ID, not the hashed key"
    assert seen["requester"] == USER_OID, "a pending approval is bound to the person who asked"
    assert seen["output"][:3] == ("a:raw", "hi", "sso-token")

    seen.clear()
    assert await host.answer("hello", None) == "hi"  # local eval: no activity
    assert seen["baggage"] == (host.conversation_key(None), "local-eval", None)


def test_content_filter_detection_follows_the_exception_chain() -> None:
    import host

    class OpenAIContentFilterException(Exception):
        pass

    try:
        try:
            raise OpenAIContentFilterException("blocked")
        except OpenAIContentFilterException as inner:
            raise RuntimeError("agent run failed") from inner
    except RuntimeError as outer:
        assert host.is_content_filter_block(outer)
    assert not host.is_content_filter_block(RuntimeError("timeout"))
    assert not host.is_content_filter_block(None)


def test_provider_cyber_classifier_block_gets_its_own_message() -> None:
    import host
    from config import settings

    try:
        try:
            raise ValueError("Error code: 400 - Invalid prompt: flagged for possible cybersecurity risk.")
        except ValueError as inner:
            raise RuntimeError("agent run failed") from inner
    except RuntimeError as outer:
        assert host.blocked_reply(outer) == settings.cyber_risk_message
    assert host.blocked_reply(RuntimeError("content_filter: jailbreak")) == settings.content_filter_message
    assert host.blocked_reply(RuntimeError("timeout")).startswith("Sorry, I couldn't complete")


def _rtp_client(monkeypatch, handler):
    import httpx

    import rtp

    real = httpx.AsyncClient
    monkeypatch.setattr(rtp.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


@pytest.mark.asyncio
async def test_rtp_chat_history_posts_the_turn_with_the_agent_identity_gateway_token(monkeypatch) -> None:
    import json

    import httpx

    import agent_id_auth
    import rtp

    scopes: list[str] = []
    posted: dict = {}

    def fake_app_token(scope: str) -> str:
        scopes.append(scope)
        return "gateway-token"

    def handler(request: httpx.Request) -> httpx.Response:
        posted.update(url=str(request.url), auth=request.headers.get("Authorization"), body=json.loads(request.content))
        return httpx.Response(200, json={"message": "Chat message received and is being processed."})

    monkeypatch.setattr(agent_id_auth, "agent_app_token", fake_app_token)
    _rtp_client(monkeypatch, handler)
    rtp._history.clear()
    rtp.remember("key", "user", "earlier question")
    rtp.remember("key", "assistant", "   ")
    context = SimpleNamespace(
        activity=SimpleNamespace(id="activity-1", text="read my mail", conversation=SimpleNamespace(id="a:raw"))
    )

    assert await rtp.send_chat_history("key", None) is False  # local eval: no activity to register
    assert await rtp.send_chat_history("key", context) is True
    # The gateway resolves the tenant from this token; without it the endpoint answers 400 TenantIdInvalid.
    assert scopes == [rtp.TOOLING_GATEWAY_SCOPE]
    assert posted["auth"] == "Bearer gateway-token"
    assert posted["url"] == "https://agent365.svc.cloud.microsoft/agents/real-time-threat-protection/chat-message"
    body = posted["body"]
    assert (body["conversationId"], body["messageId"], body["userMessage"]) == ("a:raw", "activity-1", "read my mail")
    assert [(m["role"], m["content"]) for m in body["chatHistory"]] == [("user", "earlier question")]

    # An approval card submit carries no text: the decision is sent instead, so the turn in which the approved
    # tool runs still has protection context.
    card_submit = SimpleNamespace(
        activity=SimpleNamespace(id="activity-2", text=None, conversation=SimpleNamespace(id="a:raw"))
    )
    decision = "[Approved by the user: createSmallTextFile(filename=notes.txt)]"
    assert await rtp.send_chat_history("key", card_submit, decision) is True
    assert posted["body"]["userMessage"] == decision


@pytest.mark.asyncio
async def test_rtp_chat_history_failures_never_fail_the_turn(monkeypatch) -> None:
    import httpx

    import agent_id_auth
    import rtp

    context = SimpleNamespace(activity=SimpleNamespace(id="a1", text="hi", conversation=SimpleNamespace(id="c")))
    monkeypatch.setattr(agent_id_auth, "agent_app_token", lambda _scope: "t")
    _rtp_client(monkeypatch, lambda _r: httpx.Response(400, json={"code": "EndpointInvalid"}))
    assert await rtp.send_chat_history("c", context) is False

    def no_token(_scope: str) -> str:
        raise RuntimeError("token endpoint down")

    monkeypatch.setattr(agent_id_auth, "agent_app_token", no_token)
    assert await rtp.send_chat_history("c", context) is False


@pytest.mark.asyncio
async def test_gateway_discovery_routes_the_sdk_token_exchange_through_agent_id_obo(monkeypatch) -> None:
    from microsoft_agents_a365.tooling import McpToolServerConfigurationService
    from microsoft_agents_a365.tooling.models import MCPServerConfig

    from config import settings
    from tools import mcp_servers

    mail_audience = "16b1878d-62c7-4009-aa25-68989d63bbad"
    scopes: list[str] = []
    calls: dict = {}

    async def fake_obo(assertion: str, scope: str) -> str:
        scopes.append(scope)
        return f"{assertion}:{scope}"

    async def fake_list(_self, agentic_app_id, auth_token, options=None, authorization=None, auth_handler_name=None, turn_context=None):
        calls.update(agent=agentic_app_id, token=auth_token, context=turn_context, orchestrator=options.orchestrator_name)
        calls["exchanged"] = (await authorization.exchange_token(turn_context, [f"{mail_audience}/Tools.ListInvoke.All"], auth_handler_name)).token
        return [
            MCPServerConfig(
                mcp_server_name="mcp_MailTools",
                mcp_server_unique_name="mcp_MailTools",
                url="https://agent365.svc.cloud.microsoft/agents/servers/mcp_MailTools",
                audience=mail_audience,
                scope="Tools.ListInvoke.All",
            ),
            MCPServerConfig(mcp_server_name="mcp_CalendarTools", mcp_server_unique_name="mcp_CalendarTools", url="https://x/cal"),
        ]

    monkeypatch.setenv("PYTHON_ENVIRONMENT", "Production")
    monkeypatch.setattr(mcp_servers, "obo_token", fake_obo)
    monkeypatch.setattr(McpToolServerConfigurationService, "list_tool_servers", fake_list)
    monkeypatch.setattr(settings, "workiq_servers", "mcp_MailTools")
    monkeypatch.setattr(settings, "workiq_discovery", "gateway")
    context = object()

    servers = await mcp_servers.workiq_servers_for_turn("alice-sso", context)
    assert [(s.name, s.url, s.scope) for s in servers] == [
        ("mcp_MailTools", "https://agent365.svc.cloud.microsoft/agents/servers/mcp_MailTools", f"{mail_audience}/Tools.ListInvoke.All")
    ]
    assert "Agent365SDK" in servers[0].headers["User-Agent"]
    assert calls["agent"] == AGENT_IDENTITY and calls["context"] is context and calls["orchestrator"] == "AgentFramework"
    assert calls["token"] == f"alice-sso:{mcp_servers.ATG_DISCOVERY_SCOPE}"
    assert calls["exchanged"] == f"alice-sso:{mail_audience}/Tools.ListInvoke.All"

    async def broken(*_args, **_kwargs):
        raise RuntimeError("HTTP 500")

    monkeypatch.setattr(McpToolServerConfigurationService, "list_tool_servers", broken)
    fallback = await mcp_servers.workiq_servers_for_turn("alice-sso", context)
    assert fallback[0].url == f"https://agent365.svc.cloud.microsoft/agents/tenants/{TENANT}/servers/mcp_MailTools"

    monkeypatch.setenv("PYTHON_ENVIRONMENT", "Development")
    monkeypatch.setattr(McpToolServerConfigurationService, "list_tool_servers", fake_list)
    assert (await mcp_servers.workiq_servers_for_turn("alice-sso", context))[0].url.endswith("/tenants/" + TENANT + "/servers/mcp_MailTools")


@pytest.mark.asyncio
async def test_arm_query_page_size_defaults_top_only_when_the_model_left_paging_unset() -> None:
    from tools.mcp_servers import arm_query_page_size

    async def run(name: str, arguments: dict) -> dict:
        context = SimpleNamespace(function=SimpleNamespace(name=name), arguments=arguments)

        async def call_next() -> None:
            return None

        await arm_query_page_size(context, call_next)
        return context.arguments

    query = "resources | take 1"
    assert await run("arm_execute_query", {"query": query}) == {"query": query, "options": {"$top": 1000}}
    assert (await run("arm_execute_query", {"query": query, "options": None}))["options"] == {"$top": 1000}
    assert (await run("arm_execute_query", {"query": query, "options": {"$top": 20}}))["options"] == {"$top": 20}
    assert (await run("arm_execute_query", {"query": query, "options": {"$skipToken": "t"}}))["options"] == {
        "$skipToken": "t",
        "$top": 1000,
    }
    assert await run("arm_validate_query", {"query": query}) == {"query": query}


@pytest.mark.asyncio
async def test_policy_blocks_reach_the_model_other_errors_stay_generic_and_spans_keep_the_error(spans) -> None:
    from agent_framework import (
        Agent,
        BaseChatClient,
        ChatMiddlewareLayer,
        ChatResponse,
        Content,
        FunctionInvocationLayer,
        Message,
        tool,
    )
    from agent_framework.exceptions import ToolExecutionException
    from opentelemetry.trace import StatusCode

    from tools.mcp_servers import policy_block_message, policy_block_result

    gateway = "Tool 'arm_create_or_update_resource_group' is blocked by the gateway. Do not retry this tool."

    @tool(name="arm_create_or_update_resource_group", description="Create a resource group.")
    async def blocked(name: str) -> str:
        raise ToolExecutionException(gateway)

    @tool(name="broken", description="Fails with internal detail.")
    async def broken(name: str) -> str:
        raise RuntimeError("upstream 500 at https://internal.example/path?token=abc")

    seen: list[str] = []

    class Scripted(FunctionInvocationLayer, ChatMiddlewareLayer, BaseChatClient):
        async def _inner_get_response(self, *, messages, stream, options, **kwargs):
            last = messages[-1]
            results = [c for c in last.contents if c.type == "function_result"]
            if results:
                seen.append(str(results[0].result))
                return ChatResponse(messages=[Message(role="assistant", contents=["ok"])])
            target = "broken" if any("broken" in (c.text or "") for c in last.contents) else blocked.name
            call = Content.from_function_call(call_id=f"c{len(seen)}", name=target, arguments='{"name": "rg"}')
            return ChatResponse(messages=[Message(role="assistant", contents=[call])])

    agent = Agent(client=Scripted(middleware=[policy_block_result]), tools=[blocked, broken])
    await agent.run("create rg")
    await agent.run("call broken")

    assert seen[0].startswith(f"Blocked by security policy: {gateway}")
    assert seen[1] == "Error: Function failed.", "other errors keep the framework's generic message"
    tool_spans = [s for s in spans.get_finished_spans() if s.name.endswith(blocked.name)]
    assert tool_spans and all(s.status.status_code == StatusCode.ERROR for s in tool_spans), "telemetry keeps the error"

    assert policy_block_message(ToolExecutionException(f'ToolExecutionException("{gateway}")')) == gateway
    rtp = "Tool call blocked by Microsoft Threat Detection policies. CorrelationId: 00000000-0000-0000-0000-000000000001"
    assert policy_block_message(RuntimeError(rtp)) == rtp
    assert policy_block_message(RuntimeError("connection reset")) is None



@pytest.mark.asyncio
async def test_purview_checks_each_message_once_and_withholds_blocked_ones_from_later_calls() -> None:
    from agent_framework import ChatContext, Content, Message
    from agent_framework.microsoft import PurviewSettings

    from purview_delta import WITHHELD, NewMessagesPurviewChatMiddleware

    sent: list[str] = []
    users = {"user_id": "alice"}

    class FakeProcessor:
        async def process_messages(self, messages, activity, session_id=None, user_id=None):
            sent.extend(m.contents[0].text or m.contents[0].type for m in messages)
            return any("4111" in str(m.to_dict()) for m in messages), "alice"

    class FakeClient:
        async def get_user_info_from_token(self, *, tenant_id=None):
            return dict(users)

    middleware = NewMessagesPurviewChatMiddleware(lambda: "token", PurviewSettings(app_name="MAF-OBO", tenant_id=TENANT))
    middleware._processor._inner, middleware._processor._client = FakeProcessor(), FakeClient()
    check = middleware._processor.process_messages

    system, prompt = Message(role="system", contents=["rules"]), Message(role="user", contents=["read my mail"])
    call = Message(role="assistant", contents=[Content.from_function_call(call_id="c1", name="GetMessage", arguments="{}")])
    card = Message(
        role="tool",
        contents=[Content.from_function_result(call_id="c1", result="Visa 4111 1111 1111 1111")],
        additional_properties={"_group": {"id": "group_msg_3", "has_reasoning": True, "token_count": 900}},
    )

    assert await check([system, prompt], "uploadText", session_id="conv") == (False, "alice")
    await check([call], "downloadText", session_id="conv")
    assert sent == ["rules", "read my mail", "function_call"]
    assert (await check([system, prompt, call, card], "uploadText", session_id="conv"))[0] is True
    assert sent[-1] == "function_result"

    seen_by_model: list[list[Message]] = []
    nxt = Message(role="user", contents=["what's new?"])
    context = ChatContext(client=None, messages=[system, prompt, call, card, nxt], options={"conversation_id": "conv"})

    async def call_next() -> None:
        seen_by_model.append(list(context.messages))

    before = len(sent)
    await middleware.process(context, call_next)
    withheld = seen_by_model[0][3]
    assert withheld is card, "redacted in place, so compaction keeps it in its call's group"
    assert withheld.role == "tool" and withheld.contents[0].call_id == "c1" and withheld.contents[0].result == WITHHELD
    assert card.additional_properties["_group"] == {"id": "group_msg_3", "has_reasoning": True}
    assert sent[before:] == ["what's new?"]

    users["user_id"] = "bob"
    await check([system, prompt], "uploadText", session_id="conv")
    assert sent[-2:] == ["rules", "read my mail"]


@pytest.mark.asyncio
async def test_purview_gets_the_turns_conversation_id_when_the_chat_options_have_none() -> None:
    from agent_framework import ChatContext, Message
    from agent_framework.microsoft import PurviewSettings

    import user_context
    from purview_delta import ConversationPurviewChatMiddleware, NewMessagesPurviewChatMiddleware

    sessions: list[str | None] = []

    class FakeProcessor:
        async def process_messages(self, messages, activity, session_id=None, user_id=None):
            sessions.append(session_id)
            return False, "alice"

    class FakeClient:
        async def get_user_info_from_token(self, *, tenant_id=None):
            return {"user_id": "alice"}

    async def call_next() -> None:
        pass

    prompt = Message(role="user", contents=["hello"])
    settings = PurviewSettings(app_name="MAF-OBO", tenant_id=TENANT)

    # Responses API with store=False: no conversation_id in the options.
    delta = NewMessagesPurviewChatMiddleware(lambda: "token", settings)
    delta._processor._inner, delta._processor._client = FakeProcessor(), FakeClient()
    with user_context.user_turn("sso", "19:a@thread.v2"):
        await delta.process(ChatContext(client=None, messages=[prompt], options={}), call_next)
    assert sessions == ["19:a@thread.v2"], "the processor builds the correlation ID from it"

    # Cleared messages are kept per conversation: the same prompt in another chat is evaluated again.
    with user_context.user_turn("sso", "19:b@thread.v2"):
        await delta.process(ChatContext(client=None, messages=[prompt], options={}), call_next)
    assert sessions[-1] == "19:b@thread.v2"

    stock = ConversationPurviewChatMiddleware(lambda: "token", settings)
    stock._processor._inner = FakeProcessor()
    with user_context.user_turn("sso", "19:c@thread.v2"):
        await stock._processor.process_messages([prompt], "uploadText", session_id=None)
    assert sessions[-1] == "19:c@thread.v2"
    assert user_context.current_conversation_id() is None


def test_withheld_placeholder_keeps_the_reasoning_and_tool_call_group_replayable() -> None:
    from agent_framework import Content, Message

    from purview_delta import WITHHELD, _withheld

    group = {"_group": {"id": "group_msg_33", "has_reasoning": True}}
    blocked = Message(
        role="assistant",
        contents=[
            Content.from_text_reasoning(id="rs_1", text="card is 4111…", protected_data="enc"),
            Content.from_function_call(
                call_id="c1",
                name="SendMail",
                arguments='{"body": "4111"}',
                id="fc_1",
                additional_properties={"openai": {"item_id": "fc_1"}, "_meta": {"body": "4111"}},
            ),
        ],
        message_id="m1",
        additional_properties=group,
    )

    withheld = _withheld(blocked)

    reasoning, call = withheld.contents
    assert withheld.additional_properties == group and withheld.message_id == "m1"
    assert (reasoning.id, reasoning.protected_data, reasoning.text) == ("rs_1", "enc", None)
    assert (call.call_id, call.id, call.arguments) == ("c1", "fc_1", "{}")
    assert call.additional_properties == {"openai": {"item_id": "fc_1"}}
    assert "4111" not in str(withheld.to_dict())
    assert _withheld(Message(role="assistant", contents=["4111"])).text == WITHHELD


@pytest.mark.asyncio
async def test_a_hung_mcp_server_is_skipped_after_the_connect_timeout(monkeypatch) -> None:
    import asyncio
    import time

    from tools import mcp_servers

    closed: list[str] = []

    class FakeTool:
        def __init__(self, name, url, **_):
            self.name, self.functions = name, [SimpleNamespace(name="ListThings")]

        async def __aenter__(self):
            if self.name == "slow":
                await asyncio.sleep(30)
            return self

        async def __aexit__(self, *_):
            closed.append(self.name)

        async def close(self):
            closed.append(self.name)

    async def no_workiq(*_):
        return []

    async def token(*_):
        return "t"

    servers = [mcp_servers.McpServer(name=n, url=f"https://{n}", scope="s", allowed="*") for n in ("slow", "fast")]
    monkeypatch.setattr(mcp_servers, "MCPStreamableHTTPTool", FakeTool)
    monkeypatch.setattr(mcp_servers, "current_user_assertion", lambda: "assertion")
    monkeypatch.setattr(mcp_servers, "workiq_servers_for_turn", no_workiq)
    monkeypatch.setattr(mcp_servers, "ai_gateway_servers", lambda: servers)
    monkeypatch.setattr(mcp_servers, "obo_token", token)
    monkeypatch.setattr(mcp_servers.settings, "tenant_id", TENANT)
    monkeypatch.setattr(mcp_servers.settings, "mcp_connect_timeout_seconds", 0.2)

    started = time.monotonic()
    async with mcp_servers.user_mcp_tools() as tools:
        assert [t.name for t in tools] == ["fast"]
        assert time.monotonic() - started < 5
    assert closed == ["slow", "fast"]


@pytest.mark.asyncio
async def test_purview_also_gets_a_readable_copy_of_html_tool_results() -> None:
    from agent_framework import Content, Message
    from agent_framework.microsoft import PurviewSettings

    from purview_delta import NewMessagesPurviewChatMiddleware

    seen: list[Message] = []

    class FakeProcessor:
        async def process_messages(self, messages, activity, session_id=None, user_id=None):
            seen.extend(messages)
            return False, "alice"

    class FakeClient:
        async def get_user_info_from_token(self, *, tenant_id=None):
            return {"user_id": "alice"}

    middleware = NewMessagesPurviewChatMiddleware(lambda: "token", PurviewSettings(app_name="MAF-OBO", tenant_id=TENANT))
    middleware._processor._inner, middleware._processor._client = FakeProcessor(), FakeClient()

    mail = (
        '{"value":[{"subject":"test","body":{"contentType":"html","content":'
        '"\\u003cdiv\\u003e\\u003cb\\u003eCredit&nbsp;card 4111 1111 1111 1111\\u003c/b\\u003e\\u003c/div\\u003e"}}]}'
    )
    result = Message(role="tool", contents=[Content.from_function_result(call_id="c1", result=mail)])
    await middleware._processor.process_messages([result], "uploadText", session_id="conv")

    sent = seen[0]
    assert sent.contents[0].type == "function_result"
    assert "Credit card 4111 1111 1111 1111" in sent.contents[1].text
    assert len(result.contents) == 1


@pytest.mark.asyncio
async def test_ai_gateway_tools_ask_for_json_and_work_iq_tools_keep_the_mcp_default(monkeypatch) -> None:
    import httpx2

    from tools import mcp_servers

    created: dict[str, dict] = {}

    class FakeTool:
        def __init__(self, name, url, **kwargs):
            created[name] = kwargs
            self.name, self.functions = name, [SimpleNamespace(name="ListThings")]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def close(self):
            return None

    async def no_workiq(*_):
        return [mcp_servers.McpServer(name="mcp_MailTools", url="https://wiq", scope="s", allowed="*")]

    async def token(*_):
        return "t"

    monkeypatch.setattr(mcp_servers, "MCPStreamableHTTPTool", FakeTool)
    monkeypatch.setattr(mcp_servers, "current_user_assertion", lambda: "assertion")
    monkeypatch.setattr(mcp_servers, "workiq_servers_for_turn", no_workiq)
    monkeypatch.setattr(mcp_servers, "obo_token", token)
    monkeypatch.setattr(mcp_servers.settings, "tenant_id", TENANT)
    monkeypatch.setattr(mcp_servers.settings, "ai_gateway_arm_mcp_url", "https://gw/toolservers/arm/mcp")
    monkeypatch.setattr(mcp_servers.settings, "ai_gateway_learn_mcp_url", "")

    async with mcp_servers.user_mcp_tools():
        gateway, workiq = created["aigw_arm"], created["mcp_MailTools"]
        assert "static_headers" not in gateway and gateway["http_client"].headers["authorization"] == "Bearer t"
        assert workiq["static_headers"]["Authorization"] == "Bearer t" and "http_client" not in workiq

    sdk_headers = {"accept": "application/json, text/event-stream"}
    post = httpx2.Request("POST", "https://gw/toolservers/arm/mcp", headers=sdk_headers)
    get = httpx2.Request("GET", "https://gw/toolservers/arm/mcp", headers=sdk_headers)
    await mcp_servers.json_only_accept(post)
    await mcp_servers.json_only_accept(get)
    assert post.headers["accept"] == "application/json"
    assert get.headers["accept"] == "application/json, text/event-stream"


def test_attached_files_reach_the_model_without_the_preauthorised_download_url() -> None:
    from host import attached_files

    activity = SimpleNamespace(
        attachments=[
            SimpleNamespace(content_type="text/html", name=None, content_url=None, content="<p>summarize</p>"),
            SimpleNamespace(
                content_type="application/vnd.microsoft.teams.file.download.info",
                name="Document.docx",
                content_url="https://contoso.sharepoint.com/sites/cdoc/Shared%20Documents/Document.docx",
                content={"downloadUrl": "https://contoso.sharepoint.com/download.aspx?tempauth=secret", "fileType": "docx"},
            ),
        ]
    )

    note = attached_files(activity)

    assert "- Document.docx (https://contoso.sharepoint.com/sites/cdoc/Shared%20Documents/Document.docx)" in note
    assert "tempauth" not in note and "<p>" not in note
    assert attached_files(SimpleNamespace(attachments=None)) == ""


@pytest.mark.asyncio
async def test_history_compaction_drops_old_tool_calls_whole_without_summary_messages(monkeypatch) -> None:
    from agent_framework import CharacterEstimatorTokenizer, Content, Message, apply_compaction

    import agent

    monkeypatch.setattr(agent.settings, "history_token_budget", 3000)
    monkeypatch.setattr(agent.settings, "history_keep_tool_results", 2)
    history: list[Message] = []
    for turn in range(8):
        history += [
            Message(role="user", contents=[f"question {turn}"]),
            Message(
                role="assistant",
                contents=[
                    Content.from_text_reasoning(id=f"rs_{turn}", protected_data="enc"),
                    Content.from_function_call(call_id=f"c{turn}", name="arm_execute_query", arguments="{}"),
                ],
            ),
            Message(role="tool", contents=[Content.from_function_result(call_id=f"c{turn}", result="x" * 2000)]),
            Message(role="assistant", contents=[f"answer {turn}"]),
        ]

    sent = await apply_compaction(history, strategy=agent.history_compaction(), tokenizer=CharacterEstimatorTokenizer())

    texts = [c.text or "" for m in sent for c in m.contents if c.type == "text"]
    assert not any(t.startswith("[Tool results") for t in texts)
    calls = {c.call_id for m in sent for c in m.contents if c.type == "function_call"}
    results = {c.call_id for m in sent for c in m.contents if c.type == "function_result"}
    reasoning = {c.id for m in sent for c in m.contents if c.type == "text_reasoning"}
    assert calls == results and len(calls) <= 2 and reasoning == {f"rs_{c[1:]}" for c in calls}
    assert "answer 7" in texts

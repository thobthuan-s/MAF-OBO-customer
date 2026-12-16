"""Approval gate for MCP write tools (MCP_APPROVAL_TOOLS): stop before the call, resume only on a matching decision."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

GATED = "createSmallTextFile"


@pytest.fixture
def gated_agent(monkeypatch):
    """The real run_turn / resolve_approval with a scripted model and a local tool that requires approval."""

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

    import agent

    created: list[str] = []
    results_seen: list[str] = []

    @tool(name=GATED, approval_mode="always_require", description="Create a small text file.")
    async def create_file(filename: str, contentText: str, documentLibraryId: str = "me") -> str:
        created.append(filename)
        return f"created {filename}"

    class Scripted(FunctionInvocationLayer, ChatMiddlewareLayer, BaseChatClient):
        async def _inner_get_response(self, *, messages, stream, options, **kwargs):
            last = messages[-1]
            results = [c for c in last.contents if c.type == "function_result"]
            if results:
                results_seen.append(str(results[0].result))
                return ChatResponse(messages=[Message(role="assistant", contents=[f"done: {results[0].result}"])])
            if any(c.type == "text" and "save" in (c.text or "") for c in last.contents):
                call = Content.from_function_call(
                    call_id=f"call_{len(messages)}",
                    name=GATED,
                    arguments='{"filename": "notes.txt", "contentText": "hello", "documentLibraryId": "me"}',
                )
                return ChatResponse(messages=[Message(role="assistant", contents=[call])])
            return ChatResponse(messages=[Message(role="assistant", contents=["ok"])])

    @asynccontextmanager
    async def no_mcp(_turn_context=None):
        yield []

    async def no_rtp(*_args):
        return False

    monkeypatch.setattr(agent, "build_agent", lambda: Agent(client=Scripted(), tools=[create_file]))
    monkeypatch.setattr(agent, "user_mcp_tools", no_mcp)
    monkeypatch.setattr(agent, "send_chat_history", no_rtp)
    monkeypatch.setattr(agent, "_agent", None)
    monkeypatch.setattr(agent, "_sessions", {})
    monkeypatch.setattr(agent, "_pending", {})
    return SimpleNamespace(agent=agent, created=created, results_seen=results_seen)


@pytest.mark.asyncio
async def test_run_stops_before_the_call_and_resumes_only_on_the_matching_decision(gated_agent) -> None:
    agent = gated_agent.agent

    reply = await agent.run_turn("save my notes", "conv", requester="alice")
    pending = agent.pending_approval("conv")
    assert pending is not None and gated_agent.created == [], "nothing runs before approval"
    assert pending.calls == [(GATED, {"filename": "notes.txt", "contentText": "hello", "documentLibraryId": "me"})]
    assert f"approve {pending.code}" in reply

    assert "no pending approval" in await agent.resolve_approval("conv", "000000", True, approver="alice")
    assert "Only the person" in await agent.resolve_approval("conv", pending.code, True, approver="mallory")
    assert agent.pending_approval("conv") is pending and gated_agent.created == []

    reply = await agent.resolve_approval("conv", pending.code.lower(), True, approver="alice")
    assert gated_agent.created == ["notes.txt"] and reply == "done: created notes.txt"
    assert agent.pending_approval("conv") is None


@pytest.mark.asyncio
async def test_reject_new_message_or_expiry_never_runs_the_tool(gated_agent, monkeypatch) -> None:
    agent = gated_agent.agent

    await agent.run_turn("save my notes", "conv", requester="alice")
    await agent.resolve_approval("conv", agent.pending_approval("conv").code, False, approver="alice")
    assert gated_agent.results_seen[-1] == "Error: Tool call invocation was rejected by user."

    # Moving on without deciding settles the open call as rejected, then answers the new message.
    await agent.run_turn("save my notes", "conv", requester="alice")
    assert await agent.run_turn("what's new?", "conv", requester="alice") == "ok"
    assert agent.pending_approval("conv") is None
    assert gated_agent.results_seen[-1] == "Error: Tool call invocation was rejected by user."

    await agent.run_turn("save my notes", "conv", requester="alice")
    pending = agent.pending_approval("conv")
    monkeypatch.setattr(pending, "created", pending.created - 3600)
    await agent.resolve_approval("conv", pending.code, True, approver="alice")
    assert gated_agent.created == [], "an expired approval is settled as rejected"


def test_approval_tools_are_exposed_gated_and_their_siblings_stay_hidden(monkeypatch) -> None:
    from config import settings
    from tools import mcp_servers

    sharepoint = mcp_servers.McpServer(name="mcp_SharePointRemoteServer", url="u", scope="s")
    advertised = ["findFileOrFolder", GATED, "createSmallBinaryFile", "shareFileOrFolder", "deleteFileOrFolder"]

    # On by default: the gated write is exposed behind approval, every sibling write stays hidden.
    assert settings.mcp_approval_tools == GATED
    assert mcp_servers.select_tools(sharepoint, advertised) == ["findFileOrFolder", GATED]
    assert mcp_servers.approval_mode() == {"always_require_approval": [GATED], "default": "never_require"}

    # "none" (what the deployment guides tell admins to set) turns the write off: only reads remain.
    monkeypatch.setattr(settings, "mcp_approval_tools", "none")
    assert mcp_servers.select_tools(sharepoint, advertised) == ["findFileOrFolder"]


@pytest.mark.asyncio
async def test_mcp_tools_are_built_with_the_approval_policy(monkeypatch) -> None:
    from config import settings
    from tools import mcp_servers
    import user_context

    built: list[dict] = []

    async def fake_obo(_assertion: str, _scope: str) -> str:
        return "tok"

    class FakeMcpTool:
        def __init__(self, **kwargs) -> None:
            built.append(kwargs)
            self.allowed_tools = None
            self.functions = [type("F", (), {"name": n})() for n in ("findFileOrFolder", GATED, "shareFileOrFolder")]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a) -> None:
            pass

    monkeypatch.setattr(mcp_servers, "obo_token", fake_obo)
    monkeypatch.setattr(mcp_servers, "MCPStreamableHTTPTool", FakeMcpTool)
    monkeypatch.setattr(settings, "workiq_servers", "mcp_SharePointRemoteServer")
    monkeypatch.setattr(settings, "mcp_approval_tools", GATED)

    with user_context.user_turn("alice-sso"):
        async with mcp_servers.user_mcp_tools() as tools:
            assert tools[0].allowed_tools == ["findFileOrFolder", GATED]
    assert built[0]["approval_mode"] == {"always_require_approval": [GATED], "default": "never_require"}


def test_host_reads_card_and_typed_decisions_and_shows_the_exact_arguments() -> None:
    import host
    from agent import PendingApproval

    card_submit = SimpleNamespace(text=None, value={"verb": host.APPROVAL_VERB, "code": "a1b2c3", "approved": True})
    assert host.approval_decision(card_submit) == host.ApprovalDecision("A1B2C3", True)
    assert host.approval_decision(SimpleNamespace(text="reject A1B2C3", value=None)) == host.ApprovalDecision("A1B2C3", False)
    assert host.approval_decision(SimpleNamespace(text="please approve it", value=None)) is None
    assert host.approval_decision(SimpleNamespace(text="x", value={"verb": "other"})) is None

    from agent_framework import Content

    call = Content.from_function_call(
        call_id="c1", name=GATED, arguments='{"filename": "notes.txt", "contentText": "hello", "documentLibraryId": "me"}'
    )
    pending = PendingApproval([Content.from_function_approval_request(id="c1", function_call=call)], "alice")
    card = host.approval_card(pending).content
    facts = {f["title"]: f["value"] for block in card["body"] if block["type"] == "FactSet" for f in block["facts"]}
    assert facts == {"File name": "notes.txt", "Content": "hello", "Library": "Your OneDrive"}
    assert [(a["title"], a["data"]) for a in card["actions"]] == [
        ("Approve", {"verb": host.APPROVAL_VERB, "code": pending.code, "approved": True}),
        ("Reject", {"verb": host.APPROVAL_VERB, "code": pending.code, "approved": False}),
    ]

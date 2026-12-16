"""Turn latency: MCP servers connect concurrently, and replies go out through the streaming response."""

from __future__ import annotations

import asyncio
import time

import pytest


@pytest.mark.asyncio
async def test_mcp_servers_connect_concurrently_and_keep_their_order(monkeypatch) -> None:
    from config import settings
    from tools import mcp_servers
    import user_context

    async def slow_obo(_assertion: str, _scope: str) -> str:
        await asyncio.sleep(0.2)
        return "tok"

    class SlowMcpTool:
        def __init__(self, **kwargs) -> None:
            self.name = kwargs["name"]
            self.allowed_tools = None
            self.functions = [type("F", (), {"name": "searchMessages"})()]

        async def __aenter__(self):
            await asyncio.sleep(0.3)
            return self

        async def __aexit__(self, *_a) -> None:
            pass

    monkeypatch.setattr(mcp_servers, "obo_token", slow_obo)
    monkeypatch.setattr(mcp_servers, "MCPStreamableHTTPTool", SlowMcpTool)
    monkeypatch.setattr(settings, "workiq_servers", "mcp_MailTools,mcp_SharePointRemoteServer")
    monkeypatch.setattr(settings, "ai_gateway_learn_mcp_url", "https://gw.example/default/toolservers/learn/mcp")
    monkeypatch.setattr(settings, "ai_gateway_arm_mcp_url", "https://gw.example/default/toolservers/arm/mcp")

    started = time.monotonic()
    with user_context.user_turn("alice-sso"):
        async with mcp_servers.user_mcp_tools() as tools:
            elapsed = time.monotonic() - started
            names = [t.name for t in tools]
    assert names == ["mcp_MailTools", "mcp_SharePointRemoteServer", "aigw_learn", "aigw_arm"]
    assert elapsed < 1.0, f"4 servers x 0.5 s should overlap, took {elapsed:.2f}s"


class RecordingStream:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def set_attachments(self, attachments) -> None:
        self.calls.append(("attachments", attachments))

    def queue_text_chunk(self, text: str) -> None:
        self.calls.append(("text", text))

    async def end_stream(self) -> None:
        self.calls.append(("end",))


@pytest.mark.asyncio
async def test_reply_is_streamed_with_the_approval_card_only_when_a_call_is_waiting() -> None:
    from agent_framework import Content

    import host
    from agent import PendingApproval

    plain = RecordingStream()
    await host.deliver(plain, "hello")
    assert plain.calls == [("text", "hello"), ("end",)]

    call = Content.from_function_call(call_id="c1", name="createSmallTextFile", arguments='{"filename": "a.txt"}')
    pending = PendingApproval([Content.from_function_approval_request(id="c1", function_call=call)], "alice")
    gated = RecordingStream()
    await host.deliver(gated, "Approval needed", pending)
    (kind, attachments), text, end = gated.calls
    assert kind == "attachments" and attachments[0].content_type == "application/vnd.microsoft.card.adaptive"
    assert text == ("text", "Approval needed") and end == ("end",)

    assert host.progress_text(None) == "Working on it…"
    assert host.progress_text(host.ApprovalDecision("A1B2C3", True)).startswith("Approved")

"""Purview chat middleware that sends each conversation message to Purview once instead of on every model call.

``PurviewChatPolicyMiddleware`` evaluates the full prepared request on every model call, and its processor posts one
``processContent`` per message, sequentially. In a tool loop that re-sends the whole history (system prompt, earlier
turns, every tool result) before each model call: ~80 Graph calls per turn, several seconds of latency per model call,
and duplicate Purview audit/DLP events for content already evaluated. Because blocked content stays in the session
history, one blocked message also blocked every later turn of the conversation.

This subclass keeps the middleware's behaviour (prompt check before the model, response check after, blocked
messages, user and app location) and changes what reaches the processor and the model:
- messages already cleared in this conversation, for this user, aren't sent to Purview again;
- new messages are evaluated one at a time, so the message that triggered a block is known;
- a blocked message is redacted in place in later requests: it keeps its structure (role, call and item IDs, encrypted
  reasoning, compaction group) but not its content, so neither Purview nor the model sees it again and stateless
  replay/compaction still treat the call and its result as one group;
- each tool result is also sent to Purview as readable text (JSON decoded, HTML entities decoded, tags removed). The
  processor serialises a tool result as escaped JSON, so an HTML mail reaches Purview as
  ``\\u003cb\\u003eCredit&nbsp;card 4111…``: the model reads it fine, but the "credit card" keyword that the Credit Card
  Number type needs for high confidence is lost. The model still gets the original message.

Both middlewares here also supply the turn's Bot conversation ID. The stock middleware takes it from the chat options,
which stay empty with the Responses API and ``store=False``; the processor then makes up a GUID per message as the
Purview correlation ID, so interactions can't be joined to the agent's Agent 365 records, and this module's state would
be kept per user instead of per conversation. ``ConversationPurviewChatMiddleware`` is the stock behaviour with only
this change.
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import re
from collections import OrderedDict
from collections.abc import Mapping
from typing import Any, Awaitable, Callable, Iterable

from agent_framework import ChatContext, Content, Message
from agent_framework.microsoft import PurviewChatPolicyMiddleware

from user_context import current_conversation_id

logger = logging.getLogger(__name__)

WITHHELD = "[Content withheld by Microsoft Purview policy]"
_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"[ \t\u00a0\u2000-\u200b\u202f\u3000]+")
_MAX_JSON_DEPTH = 5


def _readable(value: Any, depth: int = 0) -> list[str]:
    """Text a person would read in a tool result: JSON strings decoded (recursively), keys kept, HTML flattened."""
    if isinstance(value, Mapping):
        return [line for key, item in value.items() for line in _labelled(str(key), _readable(item, depth))]
    if isinstance(value, (list, tuple)):
        return [line for item in value for line in _readable(item, depth)]
    if not isinstance(value, str):
        return [] if value is None else [str(value)]
    text = value.strip()
    if depth < _MAX_JSON_DEPTH and text[:1] in "{[":
        try:
            return _readable(json.loads(text), depth + 1)
        except ValueError:
            pass
    text = html.unescape(_TAG.sub(" ", html.unescape(text)))
    text = _SPACE.sub(" ", text).strip()
    return [text] if text else []


def _labelled(key: str, lines: list[str]) -> list[str]:
    return [f"{key}: {lines[0]}", *lines[1:]] if lines else []


def readable_tool_text(content: Content) -> str:
    sources = [item.text for item in (content.items or []) if item.type == "text" and item.text]
    lines = _readable(sources or content.result)
    return "\n".join(dict.fromkeys(lines))


def _for_evaluation(message: Message) -> Message:
    """The message as Purview should see it: the original contents plus a readable copy of each tool result."""
    extra = [text for c in message.contents if c.type == "function_result" and (text := readable_tool_text(c))]
    if not extra:
        return message
    return Message(
        role=message.role,
        contents=[*message.contents, *extra],
        author_name=message.author_name,
        message_id=message.message_id,
        additional_properties=message.additional_properties,
    )


def _fingerprint(message: Message) -> str:
    payload = message.to_dict()
    body = {"role": payload.get("role"), "contents": payload.get("contents")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


_PROVIDER_NAMESPACE = "openai"
_LEGACY_PROVIDER_KEYS = ("status", "fc_id", "item_id", "encrypted_content")


def _provider_props(props: Mapping[str, Any] | None) -> dict[str, Any]:
    """Only the provider metadata replay needs (item IDs, status, encrypted reasoning). Other keys, such as MCP
    ``_meta`` / host payload, carry the tool result itself."""
    props = props or {}
    kept = {key: props[key] for key in _LEGACY_PROVIDER_KEYS if key in props}
    if isinstance(namespace := props.get(_PROVIDER_NAMESPACE), Mapping):
        kept[_PROVIDER_NAMESPACE] = {k: v for k, v in namespace.items() if k != "reasoning_text"}
    return kept


def _withheld(message: Message) -> Message:
    """Placeholder that keeps the message's structure and drops its readable payload.

    The compaction group annotation (``additional_properties``), item IDs, call IDs and encrypted reasoning
    (``protected_data``) are kept: stateless Responses replay needs each reasoning item next to its tool calls, and
    compaction must still see the call and its result as one group. Losing them orphans the pair and the request fails
    ("No tool call found for function call output" / "Stateless replay cannot reconstruct reasoning item(s)").
    """
    contents: list[Content] = []
    for content in message.contents:
        props = _provider_props(content.additional_properties)
        if content.type == "text_reasoning" and content.protected_data:
            contents.append(
                Content.from_text_reasoning(id=content.id, protected_data=content.protected_data, additional_properties=props)
            )
        elif content.type == "function_call":
            contents.append(
                Content.from_function_call(
                    call_id=content.call_id, name=content.name, arguments="{}", id=content.id, additional_properties=props
                )
            )
        elif content.type == "function_result":
            contents.append(
                Content.from_function_result(
                    call_id=content.call_id, id=content.id, result=WITHHELD, additional_properties=props
                )
            )
    if not any(c.type != "text_reasoning" for c in contents):
        contents.append(Content.from_text(WITHHELD))
    return Message(
        role=message.role,
        contents=contents,
        author_name=message.author_name,
        message_id=message.message_id,
        additional_properties={k: v for k, v in (message.additional_properties or {}).items() if k.startswith("_")},
    )


def _redact(message: Message) -> None:
    """Withhold a blocked message in place.

    A separate replacement message doesn't work with compaction: compaction persists exclusions and summaries onto
    the stored messages, a fresh placeholder built on every call doesn't get them, and the call's group is split (the
    assistant call and its reasoning excluded, the placeholder result still sent), which fails stateless replay with
    "Stateless replay cannot reconstruct reasoning item(s) <reasoning item from compacted group …>". Redacting the
    message itself keeps it in its group. The cached token count is dropped so the group is re-measured.
    """
    message.contents = _withheld(message).contents
    group = message.additional_properties.get("_group") if message.additional_properties else None
    if isinstance(group, dict):
        group.pop("token_count", None)
        group.pop("token_count_basis", None)


class _ConversationState:
    """Fingerprints of cleared and blocked messages per (conversation, user), most recent conversations kept."""

    def __init__(self, max_conversations: int) -> None:
        self._max = max_conversations
        self._state: OrderedDict[tuple[str, str], tuple[set[str], set[str]]] = OrderedDict()

    def get(self, key: tuple[str, str]) -> tuple[set[str], set[str]]:
        state = self._state.pop(key, None) or (set(), set())
        self._state[key] = state
        while len(self._state) > self._max:
            self._state.popitem(last=False)
        return state


def _conversation(session_id: str | None) -> str | None:
    """The conversation ID from the chat options, else the turn's Bot conversation ID."""
    return session_id or current_conversation_id()


class _WithConversation:
    """Wraps the Purview processor so every evaluation carries the turn's conversation ID."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def process_messages(
        self,
        messages: Iterable[Message],
        activity: Any,
        session_id: str | None = None,
        user_id: str | None = None,
    ) -> tuple[bool, str | None]:
        return await self._inner.process_messages(messages, activity, session_id=_conversation(session_id), user_id=user_id)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class ConversationPurviewChatMiddleware(PurviewChatPolicyMiddleware):
    """The stock chat middleware, with the turn's conversation ID passed to Purview."""

    def __init__(self, credential: Any, settings: Any, cache_provider: Any = None) -> None:
        super().__init__(credential, settings, cache_provider)
        self._processor = _WithConversation(self._processor)


class _NewMessagesOnly:
    """Wraps the Purview processor so ``process_messages`` only evaluates messages it hasn't seen before."""

    def __init__(self, inner: Any, client: Any, tenant_id: str | None, state: _ConversationState) -> None:
        self._inner = inner
        self._client = client
        self._tenant_id = tenant_id
        self._state = state

    async def key(self, session_id: str | None, user_id: str | None = None) -> tuple[str, str]:
        info = await self._client.get_user_info_from_token(tenant_id=self._tenant_id)
        return _conversation(session_id) or "", (info or {}).get("user_id") or user_id or ""

    async def process_messages(
        self,
        messages: Iterable[Message],
        activity: Any,
        session_id: str | None = None,
        user_id: str | None = None,
    ) -> tuple[bool, str | None]:
        session_id = _conversation(session_id)
        batch = list(messages)
        cleared, blocked = self._state.get(await self.key(session_id, user_id))
        fresh = [(m, fp) for m in batch if (fp := _fingerprint(m)) not in cleared]
        logger.info("Purview %s: %d of %d messages are new", getattr(activity, "value", activity), len(fresh), len(batch))
        resolved_user_id = user_id
        for message, fp in fresh:
            should_block, resolved_user_id = await self._inner.process_messages(
                [_for_evaluation(message)], activity, session_id=session_id, user_id=user_id
            )
            if should_block:
                blocked.add(fp)
                return True, resolved_user_id
            cleared.add(fp)
        return False, resolved_user_id

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class NewMessagesPurviewChatMiddleware(PurviewChatPolicyMiddleware):
    def __init__(self, credential: Any, settings: Any, cache_provider: Any = None, max_conversations: int = 500) -> None:
        super().__init__(credential, settings, cache_provider)
        self._state = _ConversationState(max_conversations)
        self._processor = _NewMessagesOnly(self._processor, self._client, settings.get("tenant_id"), self._state)

    async def process(self, context: ChatContext, call_next: Callable[[], Awaitable[None]]) -> None:
        session_id = context.options.get("conversation_id") if context.options else None
        cleared, blocked = self._state.get(await self._processor.key(session_id))
        hits = [_fingerprint(m) in blocked for m in context.messages] if blocked else []
        if any(hits):
            for message, hit in zip(context.messages, hits):
                if hit:
                    _redact(message)
                    cleared.add(_fingerprint(message))
            logger.info("Purview: withheld %d previously blocked message(s)", sum(hits))
        await super().process(context, call_next)

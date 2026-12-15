"""News tool: recent items from public RSS/Atom feeds (no authentication).

Feed content is external and untrusted. It reaches the model as a tool result, which the Purview chat middleware
evaluates on the next model call, and the prompt tells the model to treat it as data, not instructions.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Annotated, Any

import httpx
from agent_framework import tool
from defusedxml import ElementTree
from pydantic import Field

from config import settings

logger = logging.getLogger(__name__)

_ATOM = "{http://www.w3.org/2005/Atom}"
_TAG = re.compile(r"<[^>]+>")


def _text(value: str | None, limit: int = 300) -> str:
    cleaned = " ".join(html.unescape(_TAG.sub(" ", value or "")).split())
    return cleaned[:limit]


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_feed(xml_text: str, source: str) -> list[dict[str, Any]]:
    """Parse RSS 2.0 or Atom into ``{title, link, published, summary, source}`` items."""

    root = ElementTree.fromstring(xml_text)
    items: list[dict[str, Any]] = []
    for item in root.iter("item"):
        items.append(
            {
                "title": _text(item.findtext("title"), 200),
                "link": (item.findtext("link") or "").strip(),
                "published": _date(item.findtext("pubDate")),
                "summary": _text(item.findtext("description")),
                "source": source,
            }
        )
    for entry in root.iter(f"{_ATOM}entry"):
        link = entry.find(f"{_ATOM}link")
        items.append(
            {
                "title": _text(entry.findtext(f"{_ATOM}title"), 200),
                "link": (link.get("href") if link is not None else "") or "",
                "published": _date(entry.findtext(f"{_ATOM}updated") or entry.findtext(f"{_ATOM}published")),
                "summary": _text(entry.findtext(f"{_ATOM}summary") or entry.findtext(f"{_ATOM}content")),
                "source": source,
            }
        )
    return items


def select_items(items: list[dict[str, Any]], topic: str | None, max_items: int) -> list[dict[str, Any]]:
    """Rank by how many topic words appear in title or summary (at least one), then newest first."""

    words = {word.lower() for word in (topic or "").split() if len(word) > 2}
    oldest = datetime.min.replace(tzinfo=timezone.utc)

    def score(item: dict[str, Any]) -> int:
        text = f"{item['title']} {item['summary']}".lower()
        return sum(word in text for word in words)

    if words:
        items = [i for i in items if score(i) > 0]
    items = sorted(items, key=lambda i: (score(i), i["published"] or oldest), reverse=True)[:max_items]
    return [{**i, "published": i["published"].isoformat() if i["published"] else None} for i in items]


async def _fetch(client: httpx.AsyncClient, url: str) -> list[dict[str, Any]]:
    try:
        response = await client.get(url)
        response.raise_for_status()
        return parse_feed(response.text, httpx.URL(url).host)
    except Exception as exc:  # noqa: BLE001 - one bad feed must not fail the tool
        logger.warning("news feed %s failed: %s", url, type(exc).__name__)
        return []


@tool(description="Get recent Microsoft security and Azure news headlines from public feeds, optionally filtered by topic.")
async def get_latest_news(
    topic: Annotated[str | None, Field(description="Words to filter on, e.g. 'ransomware' or 'Entra'. Omit for all news.")] = None,
    max_items: Annotated[int, Field(description="Number of items to return (1-10).", ge=1, le=10)] = 5,
) -> str:
    feeds = [url.strip() for url in settings.news_feeds.split(",") if url.strip()]
    async with httpx.AsyncClient(timeout=settings.news_timeout_seconds, follow_redirects=True) as client:
        results = await asyncio.gather(*(_fetch(client, url) for url in feeds))
    selected = select_items([i for batch in results for i in batch], topic, min(max_items, settings.news_max_items))
    logger.info("news: %d feeds, topic=%r, %d items returned", len(feeds), topic, len(selected))
    return json.dumps({"topic": topic, "items": selected})

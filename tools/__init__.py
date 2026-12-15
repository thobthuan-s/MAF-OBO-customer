"""MAF-OBO tools."""

from tools.me import get_my_profile
from tools.news import get_latest_news

ALL_TOOLS = [get_latest_news, get_my_profile]

__all__ = ["ALL_TOOLS"]

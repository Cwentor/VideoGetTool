"""抖音链接解析器（兼容导出入口）。

实际实现位于 :mod:`crawlers.douyin.url_parser`，保留本模块路径以兼容既有
API 与调用方。
"""

from __future__ import annotations

from crawlers.douyin.url_parser import (
    ContentHint,
    LinkType,
    ParsedURL,
    URLParser,
    is_douyin_host,
    is_douyin_url,
)

__all__ = [
    "ContentHint",
    "LinkType",
    "ParsedURL",
    "URLParser",
    "is_douyin_host",
    "is_douyin_url",
]

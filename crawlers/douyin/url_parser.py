"""抖音链接解析与链接类型识别。

纯逻辑识别与网络重定向分离：文本提取、类型识别、ID 校验不触网；
只有短链展开通过注入的 HttpClient 完成。支持范围对齐已确认的迁移需求：
单条视频/图文/长视频、短链、分享文案嵌链、主页、合集/合辑、直播回放、
精选页 modal_id、裸 aweme_id 输入与本地 ID 校验。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal
from urllib.parse import parse_qs, urljoin, urlparse

from crawlers.douyin.ids import is_valid_sec_user_id, require_aweme_id
from crawlers.exceptions import InvalidURLFormatError

if TYPE_CHECKING:
    from crawlers.http_client import HttpClient

LinkType = Literal["video", "image_set", "long_video", "user_home", "mix"]
ContentHint = Literal["video", "image_set"]

# 匹配文本中的 http(s) 链接，到空白或中文/英文常见分隔标点结束
_URL_PATTERN: re.Pattern[str] = re.compile(
    r"https?://[^\s，。、！？,;；)）\]}>\"']+", re.IGNORECASE
)

# 仅匹配 v.douyin.com 短链
_SHORT_URL_PATTERN: re.Pattern[str] = re.compile(
    r"https?://v\.douyin\.com/[A-Za-z0-9]+/?",
    re.IGNORECASE,
)

# 允许的抖音域名（含子域；判定在 label 边界上，免疫 evil-douyin.com 等混淆）
_ALLOWED_DOMAINS: tuple[str, ...] = ("douyin.com", "iesdouyin.com")
_TRAILING_JUNK = ".,;:!?)]}。，；：！？】》」』\"'"

# 路径路由（按优先级排列：modal_id/vid 查询参数优先于路径）
_MODAL_PATTERN = re.compile(r"(?:^|[?&])(?:modal_id|vid)=(\d+)")

_PATH_ROUTES: tuple[tuple[re.Pattern[str], str, ContentHint | None], ...] = (
    (re.compile(r"^/(?:share/)?(?:video|vsdetail)/(\d+)/?$"), "video", None),
    (re.compile(r"^/(?:share/)?(?:note|slides)/(\d+)/?$"), "video", "image_set"),
    (re.compile(r"^/(?:share/)?user/([^/]+)/?$"), "user_home", None),
    (re.compile(r"^/(?:mix|collection)/(\d+)/?$"), "mix", None),
)


@dataclass(frozen=True)
class ParsedURL:
    """URL / 文本解析结果。

    ``type`` 为 ``'video'`` / ``'image_set'`` / ``'long_video'`` 时 ``aweme_id`` 必填；
    为 ``'user_home'`` 时 ``sec_user_id`` 必填；为 ``'mix'`` 时 ``mix_id`` 必填。
    """

    type: str
    url: str
    aweme_id: str | None
    sec_user_id: str | None
    original_text: str
    mix_id: str | None = None
    content_hint: ContentHint | None = None


def _strip_trailing(url: str) -> str:
    """去掉 URL 末尾粘连的标点，但不破坏路径斜杠与查询等号。"""
    return url.rstrip(_TRAILING_JUNK)


def is_douyin_host(host: str | None) -> bool:
    """host 是否属于抖音官方域名（按域名 label 边界匹配）。"""
    if not host:
        return False
    normalized = host.strip().rstrip(".").lower()
    for domain in _ALLOWED_DOMAINS:
        if normalized == domain or normalized.endswith("." + domain):
            return True
    return False


def is_douyin_url(url: str) -> bool:
    """校验 URL 协议、host、端口与 userinfo，判断是否为可接受的抖音链接。"""
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    if "@" in parsed.netloc:
        return False
    if port not in (None, 80, 443):
        return False
    return is_douyin_host(host)


class URLParser:
    """抖音链接解析器（纯逻辑 + 注入 HttpClient 跟随短链）。"""

    def __init__(self, http_client: HttpClient) -> None:
        self._http_client = http_client

    # === 文本提取 ===

    def extract_url(self, text: str) -> str | None:
        """从文本中提取第一个合法抖音 URL；未找到返回 None。"""
        if not text:
            return None
        for match in _URL_PATTERN.finditer(text):
            candidate = _strip_trailing(match.group(0))
            if is_douyin_url(candidate):
                return candidate
        return None

    def extract_short_urls(self, text: str) -> list[str]:
        """提取文本中所有 v.douyin.com 短链，保持出现顺序。"""
        if not text:
            return []
        return _SHORT_URL_PATTERN.findall(text)

    # === 路由识别（不做网络请求） ===

    @staticmethod
    def _split(url: str):
        try:
            parsed = urlparse(url)
        except ValueError as exc:
            raise InvalidURLFormatError(f"URL 格式无效: {url}") from exc
        path = parsed.path or "/"
        query = parse_qs(parsed.query or "", keep_blank_values=True)
        return parsed, path, query

    @classmethod
    def _classify(cls, url: str) -> ParsedURL | None:
        """按优先级识别 URL 资源类型，返回原始 ID（未做 Snowflake 校验）。"""
        parsed, path, query = cls._split(url)

        # 1) 查询参数 modal_id / vid 优先（作品浮层，如 jingxuan?modal_id=）
        modal_match = _MODAL_PATTERN.search(f"?{parsed.query}" if parsed.query else "")
        if modal_match:
            return ParsedURL(
                type="video",
                url=url,
                aweme_id=modal_match.group(1),
                sec_user_id=None,
                original_text="",
            )

        # 2) 路径路由
        for pattern, link_type, hint in _PATH_ROUTES:
            match = pattern.match(path)
            if not match:
                continue
            value = match.group(1)
            if link_type == "user_home":
                return ParsedURL(
                    type="user_home",
                    url=url,
                    aweme_id=None,
                    sec_user_id=value,
                    original_text="",
                )
            if link_type == "mix":
                return ParsedURL(
                    type="mix",
                    url=url,
                    aweme_id=None,
                    sec_user_id=None,
                    original_text="",
                    mix_id=value,
                )
            return ParsedURL(
                type="video",
                url=url,
                aweme_id=value,
                sec_user_id=None,
                original_text="",
                content_hint=hint,
            )

        # 3) 查询参数：aweme_id / mix_id / sec_user_id / sec_uid
        for key in ("aweme_id",):
            values = query.get(key)
            if values and values[0].strip():
                return ParsedURL(
                    type="video",
                    url=url,
                    aweme_id=values[0].strip(),
                    sec_user_id=None,
                    original_text="",
                )
        for key in ("mix_id",):
            values = query.get(key)
            if values and values[0].strip():
                return ParsedURL(
                    type="mix",
                    url=url,
                    aweme_id=None,
                    sec_user_id=None,
                    original_text="",
                    mix_id=values[0].strip(),
                )
        for key in ("sec_user_id", "sec_uid"):
            values = query.get(key)
            if values and values[0].strip():
                return ParsedURL(
                    type="user_home",
                    url=url,
                    aweme_id=None,
                    sec_user_id=values[0].strip(),
                    original_text="",
                )

        # 4) /share/user/?sec_uid=... 空路径段形态已由上面查询参数覆盖
        if path.rstrip("/") in ("/share/user", "/user"):
            return None
        return None

    def identify_type(self, url: str) -> str:
        """识别链接类型（不做 ID 有效性校验）。"""
        classified = self._classify(url)
        if classified is None:
            raise InvalidURLFormatError(f"无法识别的抖音链接类型: {url}")
        return classified.type

    @staticmethod
    def extract_aweme_id(url: str) -> str | None:
        """从 URL 中提取原始 aweme_id（查询参数 modal_id/vid/aweme_id 优先）。"""
        try:
            parsed, path, query = URLParser._split(url)
        except InvalidURLFormatError:
            return None
        if parsed.query:
            modal = _MODAL_PATTERN.search(f"?{parsed.query}")
            if modal:
                return modal.group(1)
        for key in ("aweme_id", "modal_id", "vid"):
            values = query.get(key)
            if values and values[0].strip():
                return values[0].strip()
        match = re.match(r"^/(?:share/)?(?:video|vsdetail|note|slides)/(\d+)/?$", path)
        return match.group(1) if match else None

    @staticmethod
    def extract_sec_user_id(url: str) -> str | None:
        """从 URL 中提取 sec_user_id（与 v5 一致支持 sec_uid / sec_user_id）。"""
        try:
            _, path, query = URLParser._split(url)
        except InvalidURLFormatError:
            return None
        for key in ("sec_user_id", "sec_uid"):
            values = query.get(key)
            if values and values[0].strip():
                return values[0].strip()
        match = re.match(r"^/(?:share/)?user/([^/]+)/?$", path)
        return match.group(1) if match else None

    # === 短链展开 ===

    @staticmethod
    def _is_douyin_url(url: str) -> bool:
        """兼容旧内部方法名：委托模块级 ``is_douyin_url``。"""
        return is_douyin_url(url)

    async def follow_redirect(self, short_url: str) -> str:
        """跟随短链重定向（最多 5 跳），每跳目标都必须是抖音域名。"""
        current = short_url
        for _ in range(5):
            response = await self._http_client.get(current, use_cookie_pool=False)
            headers = getattr(response, "headers", {}) or {}
            location = headers.get("location") if hasattr(headers, "get") else None
            if not location:
                final = getattr(response, "url", None)
                final_url = final if isinstance(final, str) and final else current
                if not is_douyin_url(final_url):
                    raise InvalidURLFormatError(f"短链落地到非抖音域名，已拒绝: {final_url[:120]}")
                return final_url
            resolved = urljoin(current, location)
            if not is_douyin_url(resolved):
                raise InvalidURLFormatError(f"短链重定向到非抖音域名，已拒绝: {resolved[:120]}")
            resolved_host = (urlparse(resolved).hostname or "").lower().rstrip(".")
            if resolved_host != "v.douyin.com" or self._classify(resolved) is not None:
                return resolved
            current = resolved
        raise InvalidURLFormatError(f"短链重定向次数过多: {short_url[:120]}")

    # === 主入口 ===

    async def parse(self, text: str) -> ParsedURL:
        """解析用户输入的文本（链接、分享文案或裸 aweme_id）。"""
        raw = (text or "").strip()
        if not raw:
            raise InvalidURLFormatError("输入为空")

        # 裸 aweme_id 输入
        if raw.isdigit():
            aweme_id = require_aweme_id(raw, field="aweme_id")
            return ParsedURL(
                type="video",
                url=f"https://www.douyin.com/video/{aweme_id}",
                aweme_id=aweme_id,
                sec_user_id=None,
                original_text=text,
            )

        url = self.extract_url(raw)
        if url is None:
            raise InvalidURLFormatError(f"文本中未找到抖音链接: {text!r}")

        # 短链需展开
        parsed_for_host = urlparse(url)
        if (parsed_for_host.hostname or "").lower().rstrip(".") == "v.douyin.com":
            final_url = await self.follow_redirect(url)
        else:
            final_url = url

        classified = self._classify(final_url)
        if classified is None:
            raise InvalidURLFormatError(f"无法识别的抖音链接类型: {final_url}")

        if classified.type == "user_home":
            sec_user_id = classified.sec_user_id or ""
            if not is_valid_sec_user_id(sec_user_id):
                raise InvalidURLFormatError(f"用户主页 ID 格式无效: {sec_user_id!r}")
            return ParsedURL(
                type="user_home",
                url=final_url,
                aweme_id=None,
                sec_user_id=sec_user_id,
                original_text=text,
            )

        if classified.type == "mix":
            mix_id = require_aweme_id(classified.mix_id or "", field="mix_id")
            return ParsedURL(
                type="mix",
                url=final_url,
                aweme_id=None,
                sec_user_id=None,
                original_text=text,
                mix_id=mix_id,
            )

        aweme_id = require_aweme_id(
            classified.aweme_id or "",
            field="aweme_id",
        )
        return ParsedURL(
            type="video",
            url=final_url,
            aweme_id=aweme_id,
            sec_user_id=None,
            original_text=text,
            content_hint=classified.content_hint,
        )


__all__ = [
    "ContentHint",
    "LinkType",
    "ParsedURL",
    "URLParser",
    "is_douyin_host",
    "is_douyin_url",
]

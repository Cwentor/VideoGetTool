"""用户主页作品列表抓取器。

分页调用 ``aweme/v1/web/aweme/post/``，按类型 / 数量 / 时间段过滤后
异步产出 :class:`PostItem`。字段解析复用 :mod:`crawlers.douyin.parser`。

抓取主流程（:meth:`UserHomeCrawler.fetch_user_posts`）支持：
- ``max_count=0`` 不限制数量，自动跨页抓取直到日期下界或无更多数据；
- ``date`` 单日筛选或 ``start_date``/``end_date`` 日期范围（按本地时区日期边界计算）；
- 跨页 ``aweme_id`` 去重；``fetch_user_posts_list`` 提供按发布时间从新到旧的全局排序结果；
- 非置顶作品发布时间早于 ``start_date`` 整页越界时停止翻页（置顶老作品不误触停）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from app.logger import get_logger
from crawlers import api_spec
from crawlers.douyin.models import PostItem
from crawlers.douyin.parser import (
    detect_video_type,
    format_duration,
    format_publish_time,
    parse_post_item,
    response_status_code,
)
from crawlers.exceptions import UserNotFoundError
from crawlers.utils import safe_int

if TYPE_CHECKING:
    from crawlers.http_client import HttpClient
    from crawlers.signer import Signer

logger = get_logger(__name__)

HomeFilterType = Literal["all", "video", "image_set", "long_video"]


def local_date_to_timestamp(date_str: str, end_of_day: bool = False) -> float:
    """将 ``YYYY-MM-DD`` 转为本地时区当日 00:00:00（或 23:59:59.999999）Unix 秒。

    严格校验 ``YYYY-MM-DD`` 格式与真实日历日期，非法输入抛 ``ValueError``。
    """
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    if dt.strftime("%Y-%m-%d") != date_str:
        raise ValueError(f"日期格式非法（需 YYYY-MM-DD）: {date_str}")
    if end_of_day:
        dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
    return dt.timestamp()


def normalize_date_range(
    start_date: str | None = None,
    end_date: str | None = None,
    date: str | None = None,
) -> tuple[str | None, str | None]:
    """规范化并校验日期筛选参数，返回 ``(有效起始日期, 有效结束日期)``。

    空字符串视为未指定；``date`` 仅在对应端未指定时生效（单日筛选）。
    非法日期格式或起始日期晚于结束日期抛 ``ValueError``。
    """
    start = (start_date or None) or (date or None)
    end = (end_date or None) or (date or None)
    start_ts = local_date_to_timestamp(start, end_of_day=False) if start else None
    end_ts = local_date_to_timestamp(end, end_of_day=True) if end else None
    if start_ts is not None and end_ts is not None and start_ts > end_ts:
        raise ValueError(f"起始日期晚于结束日期: {start} > {end}")
    return start, end


class HomeFilters:
    """主页抓取过滤条件（保持既有构造接口，新增可选 ``date`` 单日参数）。

    ``max_count <= 0`` 表示不限制数量；``date`` 在 ``start_date``/``end_date``
    未显式指定时同时作为起止日期（即筛选单日）。
    """

    __slots__ = ("type_filter", "max_count", "start_date", "end_date", "date")

    def __init__(
        self,
        type_filter: HomeFilterType = "all",
        max_count: int = 0,
        start_date: str | None = None,
        end_date: str | None = None,
        date: str | None = None,
    ) -> None:
        self.type_filter = type_filter
        self.max_count = max_count
        self.start_date = start_date
        self.end_date = end_date
        self.date = date

    @property
    def effective_start_date(self) -> str | None:
        return (self.start_date or None) or (self.date or None)

    @property
    def effective_end_date(self) -> str | None:
        return (self.end_date or None) or (self.date or None)

    def __repr__(self) -> str:
        return (
            f"HomeFilters(type_filter={self.type_filter!r}, max_count={self.max_count!r}, "
            f"start_date={self.start_date!r}, end_date={self.end_date!r}, date={self.date!r})"
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, HomeFilters):
            return NotImplemented
        return (
            self.type_filter == other.type_filter
            and self.max_count == other.max_count
            and self.start_date == other.start_date
            and self.end_date == other.end_date
            and self.date == other.date
        )


class UserHomeCrawler:
    """用户主页作品抓取器。"""

    def __init__(self, http_client: HttpClient, signer: Signer) -> None:
        self._http_client = http_client
        self._signer = signer

    @staticmethod
    def _build_post_params(sec_user_id: str, max_cursor: int) -> dict:
        return api_spec.build_post_params(sec_user_id, max_cursor, api_spec.POST_PAGE_SIZE)

    @staticmethod
    def _detect_type(aweme: dict) -> str:
        return detect_video_type(aweme)

    @staticmethod
    def _format_create_time(create_time: int | None) -> str:
        return format_publish_time(create_time) or ""

    @staticmethod
    def _format_duration(ms: int | None) -> str | None:
        return format_duration(ms)

    @classmethod
    def _build_post_item(cls, aweme: dict) -> PostItem:
        return parse_post_item(aweme)

    @staticmethod
    def _date_to_timestamp(date_str: str | None, end_of_day: bool = False) -> float | None:
        """保留既有 UTC 日期解析语义（供旧调用方与测试使用）。"""
        if date_str is None:
            return None
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=UTC)
        except ValueError:
            logger.warning("日期格式无法解析: %s", date_str)
            return None
        if end_of_day:
            dt = dt.replace(hour=23, minute=59, second=59)
        return dt.timestamp()

    @staticmethod
    def _local_date_ts(date_str: str | None, end_of_day: bool = False) -> float | None:
        if date_str is None:
            return None
        try:
            return local_date_to_timestamp(date_str, end_of_day=end_of_day)
        except (ValueError, TypeError):
            logger.warning("日期格式无法解析: %s", date_str)
            return None

    @staticmethod
    def _parse_iso8601_to_timestamp(iso_str: str) -> float | None:
        try:
            return datetime.strptime(iso_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
        except (ValueError, TypeError):
            logger.warning("ISO8601 时间无法解析: %s", iso_str)
            return None

    @classmethod
    def _match_filters(cls, item: PostItem, filters: HomeFilters) -> bool:
        if filters.type_filter != "all" and item.type != filters.type_filter:
            return False
        effective_start = filters.effective_start_date
        effective_end = filters.effective_end_date
        if effective_start is not None or effective_end is not None:
            if not item.create_time:
                return False
            item_ts = cls._parse_iso8601_to_timestamp(item.create_time)
            if item_ts is None:
                return False
            if effective_start is not None:
                start_ts = cls._date_to_timestamp(effective_start, end_of_day=False)
                if start_ts is not None and item_ts < start_ts:
                    return False
            if effective_end is not None:
                end_ts = cls._date_to_timestamp(effective_end, end_of_day=True)
                if end_ts is not None and item_ts > end_ts:
                    return False
        return True

    @classmethod
    def _match_local_range(
        cls,
        item: PostItem,
        type_filter: str,
        start_ts: float | None,
        end_ts: float | None,
    ) -> bool:
        """主流程过滤器：日期边界由调用方预解析为本地时区时间戳。"""
        if type_filter != "all" and item.type != type_filter:
            return False
        if start_ts is not None or end_ts is not None:
            if not item.create_time:
                return False
            item_ts = cls._parse_iso8601_to_timestamp(item.create_time)
            if item_ts is None:
                return False
            if start_ts is not None and item_ts < start_ts:
                return False
            if end_ts is not None and item_ts > end_ts:
                return False
        return True

    @classmethod
    def _sort_items_by_time_desc(cls, items: list[PostItem]) -> list[PostItem]:
        return sorted(
            items,
            key=lambda i: cls._parse_iso8601_to_timestamp(i.create_time) or 0.0,
            reverse=True,
        )

    async def fetch_user_posts(
        self,
        sec_user_id: str,
        filters: HomeFilters,
        cookie: str,
        progress_callback: Callable[[int], None] | None = None,
    ) -> AsyncIterator[PostItem]:
        """分页抓取用户主页作品，按过滤条件逐条产出（保持页面顺序、跨页去重）。

        - ``max_count <= 0`` 不限制数量；``> 0`` 达到上限即停止；
        - 跨页按 ``aweme_id`` 去重，重复作品只产出一次；
        - 日期边界按本地时区计算；某页非置顶作品全部早于 ``start_date`` 时，
          产出完本页匹配项后终止翻页（后续页只会更旧）。
        """
        max_cursor = 0
        seen_cursors: set[int] = {0}
        seen_aweme_ids: set[str] = set()
        yielded_count = 0
        fetched_count = 0
        max_count = filters.max_count if filters.max_count and filters.max_count > 0 else 0
        start_ts = self._local_date_ts(filters.effective_start_date, end_of_day=False)
        end_ts = self._local_date_ts(filters.effective_end_date, end_of_day=True)
        logger.info("开始抓取主页 sec_user_id=%s filters=%s", sec_user_id, filters)

        while True:
            params = self._build_post_params(sec_user_id, max_cursor)
            response = await self._http_client.get(
                api_spec.AWEME_POST_URL,
                params=params,
                use_cookie_pool=False,
                cookie=cookie,
            )
            try:
                payload = response.json()
            except ValueError as exc:
                logger.error("主页响应 JSON 解析失败: sec_user_id=%s error=%s", sec_user_id, exc)
                raise UserNotFoundError(f"主页响应非 JSON: {exc}") from exc
            if not isinstance(payload, dict):
                raise UserNotFoundError("主页响应结构异常")

            status_code = payload.get("status_code")
            if response_status_code(payload) != 0:
                status_msg = payload.get("status_msg") or "未知错误"
                logger.warning(
                    "主页业务错误: sec_user_id=%s status_code=%s msg=%s",
                    sec_user_id,
                    status_code,
                    status_msg,
                )
                raise UserNotFoundError(f"用户主页不存在或不可见（{status_code}: {status_msg}）")

            aweme_list = payload.get("aweme_list")
            if not isinstance(aweme_list, list):
                aweme_list = []
            has_more = payload.get("has_more")
            next_cursor = payload.get("max_cursor")

            page_matched: list[PostItem] = []
            page_non_top_ts: list[float] = []
            for aweme in aweme_list:
                if not isinstance(aweme, dict):
                    continue
                fetched_count += 1
                if safe_int(aweme.get("is_top")) != 1:
                    raw_ts = safe_int(aweme.get("create_time"))
                    if raw_ts > 0:
                        page_non_top_ts.append(float(raw_ts))
                item = self._build_post_item(aweme)
                if item.aweme_id:
                    if item.aweme_id in seen_aweme_ids:
                        continue
                    seen_aweme_ids.add(item.aweme_id)
                if self._match_local_range(item, filters.type_filter, start_ts, end_ts):
                    page_matched.append(item)

            # 流式入口保持原页面顺序（兼容既有调用方）；
            # 需要严格按发布时间排序的结果由 fetch_user_posts_list / API / Repository 统一排序
            for item in page_matched:
                yield item
                yielded_count += 1
                if max_count > 0 and yielded_count >= max_count:
                    self._invoke_progress(progress_callback, fetched_count)
                    return

            self._invoke_progress(progress_callback, fetched_count)

            if safe_int(has_more) != 1:
                return

            # 日期下界：本页非置顶作品已全部早于 start_date，后续页不再可能命中
            if start_ts is not None and page_non_top_ts and max(page_non_top_ts) < start_ts:
                logger.info(
                    "主页到达日期下界，终止翻页: sec_user_id=%s start_date=%s",
                    sec_user_id,
                    filters.effective_start_date,
                )
                return

            try:
                next_cursor_val = int(next_cursor)
            except (ValueError, TypeError):
                logger.warning(
                    "主页游标无效，终止抓取: sec_user_id=%s cursor=%r",
                    sec_user_id,
                    next_cursor,
                )
                return
            if next_cursor_val == max_cursor or next_cursor_val in seen_cursors:
                logger.warning(
                    "主页游标未变化或重复，终止抓取: sec_user_id=%s cursor=%s",
                    sec_user_id,
                    max_cursor,
                )
                return
            if next_cursor_val < 0:
                logger.warning(
                    "主页游标为负，终止抓取: sec_user_id=%s cursor=%s",
                    sec_user_id,
                    next_cursor_val,
                )
                return
            seen_cursors.add(next_cursor_val)
            max_cursor = next_cursor_val
            from crawlers.http_client import pagination_throttle

            await pagination_throttle()

    async def fetch_user_posts_list(
        self,
        sec_user_id: str,
        filters: HomeFilters,
        cookie: str,
        progress_callback: Callable[[int], None] | None = None,
    ) -> list[PostItem]:
        """一次性抓取并按发布时间全局从新到旧排序（自动去重）。"""
        items = [
            item
            async for item in self.fetch_user_posts(
                sec_user_id, filters, cookie, progress_callback
            )
        ]
        return self._sort_items_by_time_desc(items)

    @staticmethod
    def _invoke_progress(
        progress_callback: Callable[[int], None] | None,
        fetched_count: int,
    ) -> None:
        if progress_callback is None:
            return
        try:
            progress_callback(fetched_count)
        except Exception as exc:
            logger.warning("进度回调异常（已忽略）: %s", exc)


__all__ = [
    "HomeFilters",
    "HomeFilterType",
    "PostItem",
    "UserHomeCrawler",
    "local_date_to_timestamp",
    "normalize_date_range",
]

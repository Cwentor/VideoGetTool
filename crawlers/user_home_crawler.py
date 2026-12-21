"""用户主页作品列表抓取器。

分页调用 ``aweme/v1/web/aweme/post/``，按类型 / 数量 / 时间段过滤后
异步产出 :class:`PostItem`。字段解析复用 :mod:`crawlers.douyin.parser`。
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


class HomeFilters:
    """主页抓取过滤条件（保持既有构造接口）。"""

    __slots__ = ("type_filter", "max_count", "start_date", "end_date")

    def __init__(
        self,
        type_filter: HomeFilterType = "all",
        max_count: int = 0,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> None:
        self.type_filter = type_filter
        self.max_count = max_count
        self.start_date = start_date
        self.end_date = end_date

    def __repr__(self) -> str:
        return (
            f"HomeFilters(type_filter={self.type_filter!r}, max_count={self.max_count!r}, "
            f"start_date={self.start_date!r}, end_date={self.end_date!r})"
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, HomeFilters):
            return NotImplemented
        return (
            self.type_filter == other.type_filter
            and self.max_count == other.max_count
            and self.start_date == other.start_date
            and self.end_date == other.end_date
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
        if filters.start_date is not None or filters.end_date is not None:
            if not item.create_time:
                return False
            item_ts = cls._parse_iso8601_to_timestamp(item.create_time)
            if item_ts is None:
                return False
            if filters.start_date is not None:
                start_ts = cls._date_to_timestamp(filters.start_date, end_of_day=False)
                if start_ts is not None and item_ts < start_ts:
                    return False
            if filters.end_date is not None:
                end_ts = cls._date_to_timestamp(filters.end_date, end_of_day=True)
                if end_ts is not None and item_ts > end_ts:
                    return False
        return True

    async def fetch_user_posts(
        self,
        sec_user_id: str,
        filters: HomeFilters,
        cookie: str,
        progress_callback: Callable[[int], None] | None = None,
    ) -> AsyncIterator[PostItem]:
        """分页抓取用户主页作品，按过滤条件逐条产出。"""
        max_cursor = 0
        yielded_count = 0
        fetched_count = 0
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

            for aweme in aweme_list:
                if not isinstance(aweme, dict):
                    continue
                fetched_count += 1
                item = self._build_post_item(aweme)
                if self._match_filters(item, filters):
                    yield item
                    yielded_count += 1
                    if filters.max_count > 0 and yielded_count >= filters.max_count:
                        self._invoke_progress(progress_callback, fetched_count)
                        return

            self._invoke_progress(progress_callback, fetched_count)

            if safe_int(has_more) != 1:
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
            if next_cursor_val == max_cursor:
                logger.warning(
                    "主页游标未变化，终止抓取: sec_user_id=%s cursor=%s",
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
            max_cursor = next_cursor_val
            from crawlers.http_client import pagination_throttle

            await pagination_throttle()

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


__all__ = ["HomeFilters", "HomeFilterType", "PostItem", "UserHomeCrawler"]

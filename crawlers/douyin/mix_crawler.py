"""抖音合集 / 合辑完整解析抓取器。

调用 ``aweme/v1/web/mix/aweme/`` 按 cursor 分页拉取合集内全部作品，
直接解析 ``aweme_list`` 中的完整作品节点，避免对每条作品二次请求详情。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from app.logger import get_logger
from crawlers import api_spec
from crawlers.douyin.models import VideoInfo
from crawlers.douyin.parser import parse_aweme_detail, response_status_code
from crawlers.exceptions import MixNotFoundError
from crawlers.utils import safe_int

if TYPE_CHECKING:
    from crawlers.http_client import HttpClient
    from crawlers.signer import Signer

logger = get_logger(__name__)

MAX_MIX_PAGES = 200


class MixCrawler:
    """合集作品列表抓取器。"""

    def __init__(self, http_client: HttpClient, signer: Signer) -> None:
        self._http_client = http_client
        self._signer = signer

    @staticmethod
    def _build_mix_params(mix_id: str, cursor: int) -> dict:
        return api_spec.build_mix_posts_params(mix_id, cursor, api_spec.MIX_PAGE_SIZE)

    async def fetch_mix_items(
        self,
        mix_id: str,
        cookie: str,
    ) -> AsyncIterator[VideoInfo]:
        """分页产出合集内全部作品详情。"""
        cursor = 0
        logger.info("开始抓取合集 mix_id=%s", mix_id)
        for _page in range(MAX_MIX_PAGES):
            params = self._build_mix_params(mix_id, cursor)
            response = await self._http_client.get(
                api_spec.MIX_AWEME_URL,
                params=params,
                use_cookie_pool=False,
                cookie=cookie,
            )
            try:
                payload = response.json()
            except ValueError as exc:
                raise MixNotFoundError(f"合集响应非 JSON: {exc}") from exc
            if not isinstance(payload, dict):
                raise MixNotFoundError("合集响应结构异常")

            status_code = payload.get("status_code")
            if response_status_code(payload) != 0:
                status_msg = payload.get("status_msg") or "未知错误"
                logger.warning(
                    "合集业务错误: mix_id=%s status_code=%s msg=%s",
                    mix_id,
                    status_code,
                    status_msg,
                )
                raise MixNotFoundError(f"合集不存在或不可见（{status_code}: {status_msg}）")

            aweme_list = payload.get("aweme_list")
            if isinstance(aweme_list, list):
                for aweme in aweme_list:
                    if isinstance(aweme, dict):
                        yield parse_aweme_detail(aweme)

            has_more = safe_int(payload.get("has_more")) == 1
            if not has_more:
                return
            next_cursor_raw = payload.get("cursor", payload.get("max_cursor"))
            try:
                next_cursor = int(next_cursor_raw)
            except (TypeError, ValueError):
                logger.warning(
                    "合集游标无效，终止抓取: mix_id=%s cursor=%r", mix_id, next_cursor_raw
                )
                return
            if next_cursor == cursor or next_cursor < 0:
                logger.warning(
                    "合集游标未前进，终止抓取: mix_id=%s cursor=%s next=%s",
                    mix_id,
                    cursor,
                    next_cursor,
                )
                return
            cursor = next_cursor
            from crawlers.http_client import pagination_throttle

            await pagination_throttle()
        logger.warning("合集分页达到上限 %d 页，停止抓取: mix_id=%s", MAX_MIX_PAGES, mix_id)


__all__ = ["MixCrawler"]

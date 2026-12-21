"""抖音作品详情解析入口。

网络请求与字段提取分离：字段解析逻辑集中在 :mod:`crawlers.douyin.parser`，
本模块负责调用 ``aweme/v1/web/aweme/detail/`` 并按统一异常契约返回 VideoInfo。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.logger import get_logger
from crawlers import api_spec
from crawlers.douyin.ids import require_aweme_id
from crawlers.douyin.models import PostItem, VideoInfo, VideoType
from crawlers.douyin.parser import (
    detect_video_type,
    extract_clean_url,
    extract_cover_url,
    extract_image_urls,
    extract_item_types,
    extract_item_video_urls,
    extract_statistics,
    extract_tags,
    extract_watermark_url,
    format_duration,
    format_publish_time,
    parse_aweme_detail,
    parse_post_item,
    response_status_code,
)
from crawlers.exceptions import VideoNotFoundError

if TYPE_CHECKING:
    from crawlers.http_client import HttpClient
    from crawlers.signer import Signer

logger = get_logger(__name__)


class VideoParser:
    """视频 / 图集详情解析器。"""

    def __init__(self, http_client: HttpClient, signer: Signer) -> None:
        self._http_client = http_client
        self._signer = signer

    # === 兼容旧静态辅助方法（委托共享解析器） ===
    @staticmethod
    def _detect_video_type(detail: dict) -> VideoType:
        return detect_video_type(detail)

    @staticmethod
    def _format_duration(ms: int) -> str:
        return format_duration(ms) or f"{ms // 1000}s"

    @staticmethod
    def _extract_tags(detail: dict) -> list[str]:
        return extract_tags(detail)

    @staticmethod
    def _extract_no_watermark_url(detail: dict) -> str | None:
        return extract_clean_url(detail)

    @staticmethod
    def _extract_watermark_url(detail: dict) -> str | None:
        return extract_watermark_url(detail)

    @staticmethod
    def _extract_image_urls(detail: dict) -> list[str]:
        return extract_image_urls(detail)

    @staticmethod
    def _extract_item_video_urls(detail: dict) -> list[str]:
        return extract_item_video_urls(detail)

    @staticmethod
    def _extract_item_types(detail: dict) -> list[str]:
        return extract_item_types(detail)

    @staticmethod
    def _build_detail_params(aweme_id: str) -> dict:
        return api_spec.build_detail_params(aweme_id)

    @staticmethod
    def _format_publish_time(create_time: int | None) -> str | None:
        return format_publish_time(create_time)

    @staticmethod
    def _extract_cover_url(detail: dict) -> str:
        return extract_cover_url(detail)

    @staticmethod
    def _extract_statistics(detail: dict) -> tuple[int, int, int, int]:
        return extract_statistics(detail)

    @classmethod
    def _build_video_info(cls, detail: dict) -> VideoInfo:
        return parse_aweme_detail(detail)

    async def parse_video(self, aweme_id: str, cookie: str) -> VideoInfo:
        """解析单个作品详情。"""
        aweme_id = require_aweme_id(aweme_id, field="aweme_id")
        params = self._build_detail_params(aweme_id)
        logger.info("解析作品 aweme_id=%s", aweme_id)
        response = await self._http_client.get(
            api_spec.AWEME_DETAIL_URL,
            params=params,
            use_cookie_pool=False,
            cookie=cookie,
        )
        try:
            payload = response.json()
        except ValueError as exc:
            logger.error("响应 JSON 解析失败: aweme_id=%s error=%s", aweme_id, exc)
            raise VideoNotFoundError(f"作品详情响应非 JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise VideoNotFoundError("作品详情响应结构异常")

        status_code = payload.get("status_code")
        if response_status_code(payload) != 0:
            status_msg = payload.get("status_msg") or "未知错误"
            logger.warning(
                "作品详情业务错误: aweme_id=%s status_code=%s msg=%s",
                aweme_id,
                status_code,
                status_msg,
            )
            raise VideoNotFoundError(f"作品已删除或设为私密（{status_code}: {status_msg}）")

        detail = payload.get("aweme_detail")
        if not isinstance(detail, dict):
            logger.warning("aweme_detail 缺失或非 dict: aweme_id=%s", aweme_id)
            raise VideoNotFoundError("作品详情解析失败：aweme_detail 缺失")
        return parse_aweme_detail(detail)


__all__ = ["PostItem", "VideoInfo", "VideoParser", "VideoType", "parse_post_item"]

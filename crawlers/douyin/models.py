"""抖音解析结果数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

#: 作品类型（与既有前端 / 下载器约定一致）
VideoType = Literal["video", "image_set", "long_video"]


@dataclass(frozen=True)
class VideoInfo:
    """视频 / 图集 / 长视频详情解析结果。

    ``no_watermark_url`` 为优选无水印流（若平台未提供则为空），
    ``watermark_url`` 为带水印回退流；下载入口使用 ``primary_url``。
    """

    aweme_id: str
    type: VideoType
    title: str
    author: str
    author_sec_id: str
    duration: str | None
    cover_url: str
    no_watermark_url: str | None
    image_urls: list[str]
    publish_time: str | None
    like_count: int
    comment_count: int
    share_count: int
    collect_count: int
    tags: list[str]
    raw_json: dict
    item_video_urls: list[str] = field(default_factory=list)
    item_types: list[str] = field(default_factory=list)
    watermark_url: str | None = None

    @property
    def primary_url(self) -> str | None:
        """优先无水印流，缺失时回退到带水印流。"""
        return self.no_watermark_url or self.watermark_url

    @property
    def web_url(self) -> str:
        """作品规范网页地址（图集使用 /note/，其余使用 /video/）。"""
        if self.type == "image_set":
            return f"https://www.douyin.com/note/{self.aweme_id}"
        return f"https://www.douyin.com/video/{self.aweme_id}"

    @property
    def merged_item_urls(self) -> list[str]:
        """合并后的逐项下载 URL（动图视频优先，空值退枝到图片 URL）。"""
        if self.item_video_urls and len(self.item_video_urls) == len(self.image_urls):
            return [
                v if v else i for v, i in zip(self.item_video_urls, self.image_urls, strict=True)
            ]
        return list(self.image_urls)


@dataclass(frozen=True)
class PostItem:
    """主页作品列表项（轻量信息，供 UI 勾选与订阅扫描使用）。"""

    aweme_id: str
    title: str
    author: str
    author_sec_id: str
    cover_url: str
    type: str
    create_time: str
    duration: str | None
    image_count: int | None


__all__ = ["PostItem", "VideoInfo", "VideoType"]

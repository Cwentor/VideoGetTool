"""抖音作品响应共享解析逻辑。

详情接口、主页作品列表、合集列表返回的 aweme 节点结构一致，统一在此解析，
避免 VideoParser / UserHomeCrawler / MixCrawler 各自维护一份字段路径。
"""

from __future__ import annotations

from datetime import UTC, datetime

from crawlers.douyin.models import PostItem, VideoInfo, VideoType
from crawlers.utils import safe_int
from downloader.constants import LONG_VIDEO_DURATION_THRESHOLD

_LONG_VIDEO_DURATION_MS: int = LONG_VIDEO_DURATION_THRESHOLD * 1000


def normalize_media_url(url: str) -> str:
    """将封面 / 媒体地址统一为 HTTPS（Tauri WebView 会拦截 http 混合内容）。"""
    if url and url.startswith("http://"):
        return "https://" + url[len("http://") :]
    return url


def normalize_play_url(url: str) -> str:
    """把旧版带水印 playwm 路径替换为无水印 play 路径。"""
    if url and "playwm" in url:
        return url.replace("playwm", "play")
    return url


def _first_url(node: object) -> str | None:
    """从 ``{"url_list": [...]}`` 节点取第一个非空 URL。"""
    if not isinstance(node, dict):
        return None
    url_list = node.get("url_list")
    if not isinstance(url_list, list):
        return None
    for url in url_list:
        if isinstance(url, str) and url:
            return url
    return None


def detect_video_type(detail: dict) -> VideoType:
    """判断作品类型：图集优先，其次按时长阈值判定长视频。"""
    images = detail.get("images")
    if isinstance(images, list) and len(images) > 0:
        return "image_set"
    duration = detail.get("video", {}).get("duration", 0) or 0
    if isinstance(duration, int) and duration >= _LONG_VIDEO_DURATION_MS:
        return "long_video"
    return "video"


def format_duration(ms: int | None) -> str | None:
    """毫秒时长转展示文本：60 秒内为 ``Xs``，否则为 ``MM:SS``。"""
    if not ms or ms <= 0:
        return None
    total_seconds = ms // 1000
    if total_seconds < 60:
        return f"{total_seconds}s"
    minutes, seconds = divmod(total_seconds, 60)
    return f"{minutes}:{seconds:02d}"


def format_publish_time(create_time: int | None) -> str | None:
    """Unix 秒转 ISO8601 UTC 字符串；无效输入返回 None。"""
    if not create_time or create_time <= 0:
        return None
    return datetime.fromtimestamp(create_time, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def extract_clean_url(detail: dict) -> str | None:
    """提取首选无水印视频直链（``video.play_addr`` 优先，兼容 playwm 替换）。"""
    video = detail.get("video")
    if not isinstance(video, dict):
        return None
    raw = _first_url(video.get("play_addr"))
    if not raw:
        return None
    return normalize_media_url(normalize_play_url(raw))


def extract_watermark_url(detail: dict) -> str | None:
    """提取带水印回退直链（``video.download_addr``，其次原始 playwm 地址）。"""
    video = detail.get("video")
    if not isinstance(video, dict):
        return None
    download_url = _first_url(video.get("download_addr"))
    if download_url:
        return normalize_media_url(download_url)
    raw_play = _first_url(video.get("play_addr"))
    if raw_play and "playwm" in raw_play:
        return normalize_media_url(raw_play)
    return None


def extract_cover_url(detail: dict) -> str:
    """提取封面：优先 video.cover，其次图集首图。"""
    video = detail.get("video")
    if isinstance(video, dict):
        cover = _first_url(video.get("cover"))
        if cover:
            return normalize_media_url(cover)
    images = detail.get("images")
    if isinstance(images, list):
        for image in images:
            cover = _first_url(image)
            if cover:
                return normalize_media_url(cover)
    return ""


def extract_image_urls(detail: dict) -> list[str]:
    """提取图集逐项静态图片 URL（保持顺序）。"""
    images = detail.get("images")
    if not isinstance(images, list):
        return []
    urls: list[str] = []
    for image in images:
        if not isinstance(image, dict):
            continue
        url = _first_url(image)
        if url:
            urls.append(normalize_media_url(url))
    return urls


def extract_item_video_urls(detail: dict) -> list[str]:
    """提取图集逐项视频直链，与 images 一一对应（无视频项为空字符串）。"""
    images = detail.get("images")
    if not isinstance(images, list):
        return []
    urls: list[str] = []
    for image in images:
        if not isinstance(image, dict) or not _first_url(image):
            continue
        video = image.get("video")
        video_url: str | None = None
        if isinstance(video, dict):
            raw = _first_url(video.get("play_addr"))
            if raw:
                video_url = normalize_media_url(normalize_play_url(raw))
        urls.append(video_url or "")
    return urls


def extract_item_types(detail: dict) -> list[str]:
    """判断图集逐项媒体类型：动图视频为 'video'，其余为 'image'。"""
    images = detail.get("images")
    if not isinstance(images, list):
        return []
    types: list[str] = []
    for image in images:
        if not isinstance(image, dict) or not _first_url(image):
            continue
        if image.get("live_photo_type") == 1:
            types.append("video")
            continue
        if image.get("clip_type") in (4, 5):
            types.append("video")
            continue
        video = image.get("video")
        if isinstance(video, dict) and video.get("play_addr"):
            types.append("video")
            continue
        types.append("image")
    return types


def extract_tags(detail: dict) -> list[str]:
    """提取话题标签（去重、保持顺序）。"""
    text_extra = detail.get("text_extra")
    if not isinstance(text_extra, list):
        return []
    tags: list[str] = []
    for item in text_extra:
        if not isinstance(item, dict):
            continue
        name = item.get("hashtag_name")
        if isinstance(name, str) and name and name not in tags:
            tags.append(name)
    return tags


def extract_statistics(detail: dict) -> tuple[int, int, int, int]:
    """提取点赞/评论/分享/收藏统计，缺失或非法值按 0 处理。"""
    stats = detail.get("statistics")
    if not isinstance(stats, dict):
        return (0, 0, 0, 0)

    def _safe_int(key: str) -> int:
        value = stats.get(key)
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.isdigit():
            return int(value)
        return 0

    return (
        _safe_int("digg_count"),
        _safe_int("comment_count"),
        _safe_int("share_count"),
        _safe_int("collect_count"),
    )


def parse_aweme_detail(detail: dict) -> VideoInfo:
    """将 ``aweme_detail`` / ``aweme_list[i]`` 节点解析为 VideoInfo。"""
    video_type = detect_video_type(detail)
    author = detail.get("author") or {}
    if not isinstance(author, dict):
        author = {}

    if video_type == "image_set":
        image_urls = extract_image_urls(detail)
        item_video_urls = extract_item_video_urls(detail)
        item_types = extract_item_types(detail)
        no_watermark_url = None
        watermark_url = None
        duration: str | None = None
    else:
        image_urls = []
        item_video_urls = []
        item_types = []
        no_watermark_url = extract_clean_url(detail)
        watermark_url = extract_watermark_url(detail)
        if watermark_url == no_watermark_url:
            watermark_url = None
        raw_duration = (detail.get("video") or {}).get("duration")
        duration = format_duration(raw_duration if isinstance(raw_duration, int) else None)

    like_count, comment_count, share_count, collect_count = extract_statistics(detail)
    return VideoInfo(
        aweme_id=str(detail.get("aweme_id") or ""),
        type=video_type,
        title=str(detail.get("desc") or ""),
        author=str(author.get("nickname") or ""),
        author_sec_id=str(author.get("sec_uid") or ""),
        duration=duration,
        cover_url=extract_cover_url(detail),
        no_watermark_url=no_watermark_url,
        image_urls=image_urls,
        item_video_urls=item_video_urls,
        item_types=item_types,
        publish_time=format_publish_time(
            detail.get("create_time") if isinstance(detail.get("create_time"), int) else None
        ),
        like_count=like_count,
        comment_count=comment_count,
        share_count=share_count,
        collect_count=collect_count,
        tags=extract_tags(detail),
        raw_json=detail,
        watermark_url=watermark_url,
    )


def parse_post_item(aweme: dict) -> PostItem:
    """将主页 / 合集列表项解析为轻量 PostItem。"""
    info = parse_aweme_detail(aweme)
    return PostItem(
        aweme_id=info.aweme_id,
        title=info.title,
        author=info.author,
        author_sec_id=info.author_sec_id,
        cover_url=info.cover_url,
        type=info.type,
        create_time=info.publish_time or "",
        duration=info.duration,
        image_count=len(info.image_urls) if info.type == "image_set" else None,
    )


def response_status_code(payload: dict) -> int:
    """安全读取抖音 JSON 响应的 status_code。"""
    return safe_int(payload.get("status_code"))


__all__ = [
    "detect_video_type",
    "extract_clean_url",
    "extract_cover_url",
    "extract_image_urls",
    "extract_item_types",
    "extract_item_video_urls",
    "extract_statistics",
    "extract_tags",
    "extract_watermark_url",
    "format_duration",
    "format_publish_time",
    "normalize_media_url",
    "normalize_play_url",
    "parse_aweme_detail",
    "parse_post_item",
    "response_status_code",
]

"""爬虫 / 解析 REST API。

暴露链接解析（单条/批量/合集展开）、主页抓取与预览接口。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.models import now_iso
from backend.state import ctx
from crawlers.douyin.models import VideoInfo
from crawlers.user_home_crawler import HomeFilters, normalize_date_range

router = APIRouter()

MAX_PARSE_URLS: int = 50
_PARSE_SEMAPHORE = asyncio.Semaphore(5)


class ParseRequest(BaseModel):
    """解析请求。"""

    urls: list[str]
    task_id: int | None = None


class ParsedURLResponse(BaseModel):
    """解析结果响应。"""

    url: str
    title: str | None = None
    author: str | None = None
    author_sec_id: str | None = None
    type: str = "video"
    aweme_id: str | None = None
    sec_user_id: str | None = None
    mix_id: str | None = None
    cover_url: str | None = None
    duration: str | None = None
    image_count: int | None = None
    no_watermark_url: str | None = None
    watermark_url: str | None = None
    image_urls: list[str] | None = None
    item_video_urls: list[str] | None = None
    item_types: list[str] | None = None
    publish_time: str | None = None
    raw_json: dict | None = None
    error: str | None = None


class FetchHomeRequest(BaseModel):
    """主页抓取请求。``max_items=0`` 表示不限（自动翻页直到日期下界或无更多数据）。"""

    url: str
    max_items: int = 30
    offset: int = 0
    type_filter: str = "all"
    date: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    sort_by_publish_time: bool = False


class FetchHomeResponse(BaseModel):
    """主页抓取结果。"""

    items: list[ParsedURLResponse]
    has_more: bool = False
    total: int | None = None


def _video_info_response(video_info: VideoInfo, url: str) -> ParsedURLResponse:
    return ParsedURLResponse(
        url=url,
        title=video_info.title,
        author=video_info.author,
        author_sec_id=video_info.author_sec_id,
        type=video_info.type,
        aweme_id=video_info.aweme_id,
        cover_url=video_info.cover_url,
        duration=video_info.duration,
        image_count=len(video_info.image_urls) if video_info.image_urls else None,
        no_watermark_url=video_info.no_watermark_url,
        watermark_url=video_info.watermark_url,
        image_urls=video_info.image_urls or None,
        item_video_urls=video_info.item_video_urls or None,
        item_types=video_info.item_types or None,
        publish_time=video_info.publish_time,
        raw_json=video_info.raw_json,
    )


def _active_cookie() -> str:
    cookie = ""
    if ctx.cookie_repo is not None:
        valid_cookie = ctx.cookie_repo.get_valid()
        if valid_cookie is not None:
            cookie = valid_cookie.content
            ctx.cookie_repo.update_last_used(valid_cookie.id, now_iso())
    return cookie


@router.post("/parse", response_model=list[ParsedURLResponse])
async def parse_urls(req: ParseRequest):
    """解析抖音链接 / 分享文案 / 裸作品 ID 列表。

    合集链接会展开为多条作品结果（条数可能大于输入条数）。
    """
    if ctx.url_parser is None:
        raise HTTPException(status_code=503, detail="Service not ready")
    if len(req.urls) > MAX_PARSE_URLS:
        raise HTTPException(
            status_code=400,
            detail=f"批量解析最多 {MAX_PARSE_URLS} 个链接，当前 {len(req.urls)}",
        )
    cookie = _active_cookie()

    async def _parse_one(text: str) -> list[ParsedURLResponse]:
        async with _PARSE_SEMAPHORE:
            try:
                parsed_url = await ctx.url_parser.parse(text)
                if parsed_url.type == "mix":
                    if ctx.mix_crawler is None:
                        return [
                            ParsedURLResponse(
                                url=text,
                                type="mix",
                                mix_id=parsed_url.mix_id,
                                error="合集解析组件未就绪",
                            )
                        ]
                    items: list[ParsedURLResponse] = []
                    async for info in ctx.mix_crawler.fetch_mix_items(
                        parsed_url.mix_id or "", cookie
                    ):
                        items.append(_video_info_response(info, info.web_url))
                    if not items:
                        return [
                            ParsedURLResponse(
                                url=text,
                                type="mix",
                                mix_id=parsed_url.mix_id,
                                error="合集为空或无可下载作品",
                            )
                        ]
                    return items

                aweme_id = parsed_url.aweme_id
                if aweme_id and ctx.video_parser is not None:
                    try:
                        video_info = await ctx.video_parser.parse_video(aweme_id, cookie)
                        return [_video_info_response(video_info, text)]
                    except Exception as video_exc:
                        error_msg = f"视频详情解析失败: {video_exc}"
                        if "/vsdetail/" in text or "vsdetail" in parsed_url.url:
                            error_msg += "（直播回放可能需要粉丝灯牌等级）"
                        return [
                            ParsedURLResponse(
                                url=text,
                                type=parsed_url.type,
                                aweme_id=aweme_id,
                                error=error_msg,
                            )
                        ]
                return [
                    ParsedURLResponse(
                        url=text,
                        type=parsed_url.type,
                        aweme_id=aweme_id,
                        sec_user_id=parsed_url.sec_user_id,
                    )
                ]
            except Exception as exc:
                return [ParsedURLResponse(url=text, error=str(exc))]

    tasks = [asyncio.create_task(_parse_one(text)) for text in req.urls]
    grouped = await asyncio.gather(*tasks)
    results: list[ParsedURLResponse] = []
    for group in grouped:
        results.extend(group)
    return results


@router.post("/fetch-home", response_model=FetchHomeResponse)
async def fetch_home(req: FetchHomeRequest):
    """抓取用户主页作品列表。"""
    if ctx.user_home_crawler is None or ctx.url_parser is None:
        raise HTTPException(status_code=503, detail="Service not ready")
    if req.max_items < 0 or req.offset < 0:
        raise HTTPException(status_code=400, detail="max_items / offset 不能为负数")
    if req.type_filter not in ("all", "video", "image_set", "long_video"):
        raise HTTPException(status_code=400, detail="type_filter 参数非法")
    try:
        start_date, end_date = normalize_date_range(req.start_date, req.end_date, req.date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"日期参数非法: {exc}") from exc

    try:
        parsed_url = await ctx.url_parser.parse(req.url)
        if parsed_url.type != "user_home" or not parsed_url.sec_user_id:
            raise HTTPException(status_code=400, detail="无法从 URL 解析用户主页 ID")
        sec_user_id = parsed_url.sec_user_id
        target_count = req.max_items + req.offset if req.max_items > 0 else 0
        filters = HomeFilters(
            type_filter=req.type_filter,
            max_count=target_count,
            start_date=start_date,
            end_date=end_date,
        )
        cookie = _active_cookie()
        collected: list[ParsedURLResponse] = []
        seen_ids: set[str] = set()
        async for post in ctx.user_home_crawler.fetch_user_posts(sec_user_id, filters, cookie):
            if post.aweme_id in seen_ids:
                continue
            seen_ids.add(post.aweme_id)
            collected.append(
                ParsedURLResponse(
                    url=f"https://www.douyin.com/video/{post.aweme_id}",
                    title=post.title,
                    author=post.author,
                    author_sec_id=post.author_sec_id,
                    type=post.type,
                    aweme_id=post.aweme_id,
                    cover_url=post.cover_url,
                    duration=post.duration,
                    image_count=post.image_count,
                    publish_time=post.create_time,
                )
            )
            if target_count > 0 and len(collected) >= target_count:
                break
        # 开启 sort_by_publish_time 或带日期筛选时按发布日期从新到旧排序；
        # 默认不带日期参数保持原页面顺序以兼容旧调用方
        if req.sort_by_publish_time or start_date or end_date:
            collected.sort(key=lambda it: it.publish_time or "", reverse=True)
        has_more = target_count > 0 and len(collected) >= target_count
        items = collected[req.offset :]
        if req.max_items > 0:
            items = items[: req.max_items]
        return FetchHomeResponse(
            items=items,
            has_more=has_more,
            total=len(items),
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/preview", response_model=ParsedURLResponse)
async def preview_url(url: str):
    """预览单个链接（快速解析，返回基本信息）。"""
    if ctx.url_parser is None:
        raise HTTPException(status_code=503, detail="Service not ready")
    cookie = _active_cookie()
    try:
        parsed_url = await ctx.url_parser.parse(url)
        if parsed_url.type == "mix":
            return ParsedURLResponse(
                url=url,
                type="mix",
                mix_id=parsed_url.mix_id,
                error="合集链接请使用批量解析以展开全部作品",
            )
        aweme_id = parsed_url.aweme_id
        if aweme_id and ctx.video_parser is not None:
            try:
                video_info = await ctx.video_parser.parse_video(aweme_id, cookie)
                return _video_info_response(video_info, url)
            except Exception as video_exc:
                return ParsedURLResponse(
                    url=url,
                    type=parsed_url.type,
                    aweme_id=aweme_id,
                    error=str(video_exc),
                )
        return ParsedURLResponse(
            url=url,
            type=parsed_url.type,
            aweme_id=aweme_id,
            sec_user_id=parsed_url.sec_user_id,
        )
    except Exception as exc:
        return ParsedURLResponse(url=url, error=str(exc))

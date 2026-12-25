"""FastAPI sidecar 服务入口。

将现有 Python 爬虫/下载/数据库能力暴露为 REST API + WebSocket，
供 Tauri 前端调用。使用 lifespan 管理启动/关闭生命周期。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime

# 确保项目根目录在 sys.path 中，以便 import app/ crawlers/ downloader/
_project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import config, database
from app.logger import get_logger, setup_logger
from backend.api import config as config_router
from backend.api import cookie as cookie_router
from backend.api import covers as covers_router
from backend.api import crawler as crawler_router
from backend.api import download as download_router
from backend.api import health as health_router
from backend.api import ws as ws_router
from backend.security import HostGuardMiddleware
from backend.state import ctx


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """FastAPI 生命周期：启动时初始化，关闭时清理。"""
    log = get_logger(__name__)
    log.info("=== VideoGetTool Python Sidecar 启动 ===")

    # 1. 日志与目录
    setup_logger()
    config.ensure_app_dirs()

    # 2. 数据库初始化
    ctx.conn = database.init_default_db()
    log.info("数据库已初始化: %s", config.DB_PATH)

    # 3. Repository 层
    from app.repositories import (
        ConfigRepository,
        CookieRepository,
        MetadataRepository,
        SubscriptionRepository,
        TaskItemRepository,
        TaskRepository,
    )

    ctx.task_repo = TaskRepository(ctx.conn)
    ctx.task_item_repo = TaskItemRepository(ctx.conn)
    ctx.cookie_repo = CookieRepository(ctx.conn)
    ctx.config_repo = ConfigRepository(ctx.conn)
    ctx.metadata_repo = MetadataRepository(ctx.conn)
    # v0.4.1：订阅模式
    ctx.subscription_repo = SubscriptionRepository(ctx.conn)

    # 4. 爬虫层组件
    from crawlers.cookie_tester import CookieTester
    from crawlers.douyin.mix_crawler import MixCrawler
    from crawlers.http_client import HttpClient
    from crawlers.signer import Signer
    from crawlers.url_parser import URLParser
    from crawlers.user_home_crawler import UserHomeCrawler
    from crawlers.video_parser import VideoParser

    ctx.signer = Signer()
    ctx.http_client = HttpClient(ctx.cookie_repo, ctx.signer)
    ctx.url_parser = URLParser(ctx.http_client)
    ctx.video_parser = VideoParser(ctx.http_client, ctx.signer)
    ctx.user_home_crawler = UserHomeCrawler(ctx.http_client, ctx.signer)
    ctx.mix_crawler = MixCrawler(ctx.http_client, ctx.signer)
    ctx.cookie_tester = CookieTester(ctx.http_client, ctx.signer)

    # 4.2. 订阅模式扫描器（v0.4.1）
    from backend.services.subscription_scanner import SubscriptionScanner

    ctx.subscription_scanner = SubscriptionScanner(
        subscription_repo=ctx.subscription_repo,
        url_parser=ctx.url_parser,
        user_home_crawler=ctx.user_home_crawler,
        cookie_repo=ctx.cookie_repo,
        http_client=ctx.http_client,
    )

    # 4.5. B 站爬虫层组件（v0.4.0）
    from crawlers.bilibili import (
        BiliHttpClient,
        BiliSigner,
        BiliURLParser,
        BiliUserCrawler,
        BiliVideoParser,
    )

    ctx.bili_signer = BiliSigner()
    ctx.bili_http_client = BiliHttpClient(ctx.bili_signer)
    ctx.bili_url_parser = BiliURLParser(http_client=ctx.bili_http_client.client)
    ctx.bili_video_parser = BiliVideoParser(ctx.bili_http_client, ctx.bili_signer)
    ctx.bili_user_crawler = BiliUserCrawler(ctx.bili_http_client, ctx.bili_signer)
    log.info("B 站爬虫层组件已初始化")

    # 5. 下载调度器
    from downloader.scheduler import Scheduler

    def _on_item_completed(task_item_id: int) -> None:
        """下载完成回调：记录日志并触发 WebSocket 广播。"""
        log.info("任务项 %d 下载完成", task_item_id)
        try:
            asyncio.create_task(
                ws_router.manager.broadcast(
                    {
                        "type": "item_completed",
                        "task_item_id": task_item_id,
                        "timestamp": datetime.now().isoformat(),
                    }
                )
            )
        except Exception:
            log.exception("广播 item_completed 消息失败")

    def _on_item_failed(task_item_id: int, fail_reason: str) -> None:
        """下载失败回调：记录日志并触发 WebSocket 广播。"""
        log.warning("任务项 %d 下载失败: %s", task_item_id, fail_reason)
        try:
            asyncio.create_task(
                ws_router.manager.broadcast(
                    {
                        "type": "item_failed",
                        "task_item_id": task_item_id,
                        "fail_reason": fail_reason,
                        "timestamp": datetime.now().isoformat(),
                    }
                )
            )
        except Exception:
            log.exception("广播 item_failed 消息失败")

    def _on_task_completed(task_id: int, completed_count: int, total_count: int) -> None:
        """任务完成回调：整个 Task 的所有子项全部完成时触发 WebSocket 广播。"""
        log.info("任务 %d 全部完成（%d/%d）", task_id, completed_count, total_count)
        try:
            asyncio.create_task(
                ws_router.manager.broadcast(
                    {
                        "type": "task_completed",
                        "task_id": task_id,
                        "completed_count": completed_count,
                        "total_count": total_count,
                        "timestamp": datetime.now().isoformat(),
                    }
                )
            )
        except Exception:
            log.exception("广播 task_completed 消息失败")

    def _on_task_failed(task_id: int, failed_count: int, total_count: int) -> None:
        """任务失败回调：整个 Task 无活跃项且有失败项时触发 WebSocket 广播。"""
        log.warning("任务 %d 失败（%d/%d）", task_id, failed_count, total_count)
        try:
            asyncio.create_task(
                ws_router.manager.broadcast(
                    {
                        "type": "task_failed",
                        "task_id": task_id,
                        "failed_count": failed_count,
                        "total_count": total_count,
                        "timestamp": datetime.now().isoformat(),
                    }
                )
            )
        except Exception:
            log.exception("广播 task_failed 消息失败")

    # 进度广播串行链：保证后生成的进度消息一定在前一批之后发出，避免并发 task 乱序导致前端进度回跳
    _progress_send_chain: list[asyncio.Task | None] = [None]

    async def _send_progress_ordered(prev: asyncio.Task | None, payload: dict) -> None:
        if prev is not None:
            with contextlib.suppress(Exception):
                await prev
        try:
            await ws_router.manager.broadcast(payload)
        except Exception:
            log.exception("广播进度消息失败")

    def _on_progress(updates: list) -> None:
        """进度回调：按产生顺序串行广播进度更新。"""
        if not updates:
            return
        try:
            payload = {
                "type": "progress",
                "updates": [
                    {
                        "task_item_id": update.task_item_id,
                        "downloaded_bytes": update.downloaded_bytes,
                        "total_bytes": update.total_bytes,
                        "progress": (
                            100.0
                            if update.status == "completed" or update.status == "processing"
                            else round(
                                (update.downloaded_bytes / max(update.total_bytes, 1))
                                * 100,
                                1,
                            )
                        ),
                        "status": update.status,
                    }
                    for update in updates
                ],
                "timestamp": datetime.now().isoformat(),
            }
            prev = _progress_send_chain[0]
            task = asyncio.create_task(_send_progress_ordered(prev, payload))
            _progress_send_chain[0] = task
        except Exception:
            log.exception("广播进度消息失败")

    async def _reparse_bili_urls(task_item) -> tuple[str, str] | None:
        """B 站 DASH 直链过期重解析：请求新 playurl，返回 (video_url, audio_url)。

        审计 M10：任务项 url/audio_url 为服务端签发、隔天过期（403/404）；
        重解析换取新直链后由 Downloader 回填并重试。失败返回 None。
        """
        if ctx.bili_video_parser is None or not task_item.bvid or not task_item.cid:
            return None
        try:
            from app.crypto import decrypt_secret

            cookie = None
            if ctx.config_repo is not None:
                cookie = decrypt_secret(ctx.config_repo.get("bilibili_cookie") or "") or None
            result = await ctx.bili_video_parser.parse_playurl(
                bvid=task_item.bvid, cid=int(task_item.cid), cookie=cookie
            )
        except Exception:
            log.exception("B 站 DASH 重解析失败 task_item id=%s", task_item.id)
            return None
        if result.dash and result.video_streams and result.audio_streams:
            video = next((s for s in result.video_streams if s.url), None)
            audio = next((s for s in result.audio_streams if s.url), None)
            if video and audio:
                return (video.url, audio.url)
        if result.url:
            return (result.url, "")
        return None

    ctx.scheduler = Scheduler(
        conn=ctx.conn,
        http_client=None,
        on_item_completed=_on_item_completed,
        on_item_failed=_on_item_failed,
        on_task_completed=_on_task_completed,
        on_task_failed=_on_task_failed,
        on_progress=_on_progress,
        video_parser=ctx.video_parser,
        cookie_repository=ctx.cookie_repo,
        bili_reparser=_reparse_bili_urls,
    )

    # 6. 启动调度器
    await ctx.scheduler.start()
    await ctx.scheduler.restore_pending_tasks()

    # 6.5. 孤儿 .part 清理（审计 S3）：进程崩溃/任务删除残留的临时文件
    with contextlib.suppress(Exception):
        from downloader.cleanup import sweep_orphan_part_files

        cfg_dir = ctx.config_repo.get("download_dir") if ctx.config_repo else None
        if cfg_dir:
            removed = sweep_orphan_part_files(cfg_dir)
            if removed:
                log.info("启动清理孤儿 .part 文件 %d 个", removed)
    # 7. 启动共享 WebSocket 进度轮询任务
    await ws_router._start_shared_push()

    # 7.5. 启动订阅扫描器（v0.4.1）
    if ctx.subscription_scanner is not None:
        await ctx.subscription_scanner.start()

    # 7.6. 后台自动核对已完成文件与磁盘一致性（替代原手动“校验文件”按钮）
    from backend.services.file_reconciler import file_reconcile_loop

    ctx._bg_tasks.append(asyncio.create_task(file_reconcile_loop()))
    log.info("调度器已启动，断点续传已恢复")

    yield  # FastAPI 开始处理请求

    # 关闭阶段
    log.info("=== 关闭清理 ===")
    await ws_router._stop_shared_push()
    # 停止订阅扫描器（v0.4.1）
    if ctx.subscription_scanner is not None:
        await ctx.subscription_scanner.stop()
    await ctx.scheduler.stop()
    # 释放 HTTP 客户端连接池（B 站 + 抖音）
    if ctx.http_client is not None:
        with contextlib.suppress(Exception):
            await ctx.http_client.close()
    if ctx.bili_http_client is not None:
        with contextlib.suppress(Exception):
            await ctx.bili_http_client.close()
    with contextlib.suppress(Exception):
        ctx.conn.close()
    for task in ctx._bg_tasks:
        task.cancel()
    log.info("=== Python Sidecar 已关闭 ===")


# ===== FastAPI 应用 =====
app = FastAPI(
    title="VideoGetTool Python Sidecar",
    version="0.5.0",
    lifespan=lifespan,
)

# CORS：仅允许受信任的前端来源访问（Tauri WebView 与本地 Vite 开发服务器）。
# 不再使用通配符 + credentials（会导致任意网页可跨域调用本机 sidecar）。
# 说明：本 sidecar 监听 127.0.0.1，配合来源白名单后，
# 浏览器跨域请求（含写操作预检）会被 CORS 中间件拒绝。
ALLOWED_ORIGINS: list[str] = [
    "tauri://localhost",  # Tauri 2 macOS/移动端 WebView 来源
    "http://tauri.localhost",  # Tauri 2 Windows/Linux WebView 来源
    "https://tauri.localhost",
    "http://localhost:1420",  # Vite 开发服务器
]
# Host 守卫必须先于 CORS 注册：先拒绝非法 Host（DNS rebinding），再谈同源读。
# 注意：BaseHTTPMiddleware 不处理 WebSocket scope，WS 端点内自行调用
# backend.security.is_host_allowed 校验（见 backend/api/ws.py）。
app.add_middleware(HostGuardMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 注册路由
app.include_router(health_router.router, prefix="/api", tags=["health"])
app.include_router(download_router.router, prefix="/api/download", tags=["download"])
app.include_router(crawler_router.router, prefix="/api/crawler", tags=["crawler"])
app.include_router(cookie_router.router, prefix="/api/cookie", tags=["cookie"])
app.include_router(config_router.router, prefix="/api/config", tags=["config"])
app.include_router(ws_router.router, prefix="/api", tags=["ws"])
app.include_router(covers_router.router, prefix="/api", tags=["covers"])
# v0.4.0：B 站路由
from backend.api import bilibili as bilibili_router

app.include_router(bilibili_router.router, prefix="/api/bilibili", tags=["bilibili"])
# v0.4.1：订阅模式路由
from backend.api import subscription as subscription_router

app.include_router(subscription_router.router, prefix="/api/subscription", tags=["subscription"])


if __name__ == "__main__":
    import asyncio
    import sys

    import uvicorn

    # Windows 默认 Proactor 事件循环不支持 add_reader（curl_cffi 需要），
    # 切到 Selector 事件循环以支持 curl_cffi AsyncSession（抖音风控修复 v0.4.x）。
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    uvicorn.run("backend.app:app", host="127.0.0.1", port=18989, reload=True)

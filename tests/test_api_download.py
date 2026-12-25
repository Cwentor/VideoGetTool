"""下载 API 端点测试。"""

from __future__ import annotations

import os
import tempfile
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models import Task, TaskItem
from app.repositories import TaskItemRepository, TaskRepository
from backend.state import ctx


@pytest.fixture
def api_client(memory_db):
    """创建带内存数据库的 FastAPI TestClient（同步版，绕过线程问题）。"""
    from app.repositories import ConfigRepository, CookieRepository, MetadataRepository

    ctx.conn = memory_db
    ctx.task_repo = TaskRepository(memory_db)
    ctx.task_item_repo = TaskItemRepository(memory_db)
    ctx.cookie_repo = CookieRepository(memory_db)
    ctx.config_repo = ConfigRepository(memory_db)
    ctx.metadata_repo = MetadataRepository(memory_db)

    mock_scheduler = MagicMock()
    ctx.scheduler = mock_scheduler

    from backend.api.download import router

    app = FastAPI()
    app.include_router(router, prefix="/api/download")

    # 直接用 TestClient 默认后端
    client = TestClient(app)
    yield client
    ctx.conn = None
    ctx.task_repo = None
    ctx.task_item_repo = None
    ctx.cookie_repo = None
    ctx.config_repo = None
    ctx.metadata_repo = None
    ctx.scheduler = None


class TestTaskRouteIntegration:
    """下载任务创建与调度委托路由测试。"""

    def test_start_persists_items_and_enqueues_them(self, api_client, memory_db):
        """启动请求创建任务、任务项并将其交给调度器。"""
        ctx.config_repo.set("download_dir", "C:/Downloads/default")
        response = api_client.post(
            "/api/download/start",
            json={
                "source_type": "batch",
                "source_url": "batch.txt",
                "items": [
                    {
                        "aweme_id": "video-1",
                        "title": "视频",
                        "author": "作者",
                        "type": "video",
                        "no_watermark_url": "https://example.com/video.mp4",
                    },
                    {
                        "aweme_id": "images-1",
                        "title": "图集",
                        "type": "image_set",
                        "image_urls": ["https://example.com/1.jpg", "https://example.com/2.jpg"],
                        "item_video_urls": ["https://example.com/1.mp4", ""],
                    },
                ],
            },
        )

        assert response.status_code == 200
        task_id = response.json()["task_id"]
        task = ctx.task_repo.get(task_id)
        assert task is not None
        assert task.download_dir == "C:/Downloads/default"
        assert task.total_items == 2

        items = ctx.task_item_repo.get_by_task(task_id)
        assert len(items) == 2
        assert items[0].url == "https://example.com/video.mp4"
        assert items[1].url == "https://example.com/1.mp4\nhttps://example.com/2.jpg"
        ctx.scheduler.add_task_items.assert_called_once()
        assert {item.id for item in ctx.scheduler.add_task_items.call_args.args[0]} == {
            item.id for item in items
        }

    def test_task_list_and_scheduler_controls_delegate(self, api_client, memory_db):
        """任务列表和暂停/恢复控制路由返回状态并委托调度器。"""
        task_id = ctx.task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="https://example.com/source",
                status="pending",
                download_dir="C:/Downloads",
            )
        )
        response = api_client.get("/api/download/tasks")
        assert response.status_code == 200
        assert response.json()[0]["id"] == task_id

        scheduler = ctx.scheduler
        scheduler.pause = AsyncMock()
        scheduler.resume = AsyncMock()
        scheduler.pause_all = AsyncMock()
        scheduler.resume_all = AsyncMock()

        assert api_client.post("/api/download/pause/11").status_code == 200
        assert api_client.post("/api/download/resume/11").status_code == 200
        assert api_client.post("/api/download/pause-all").status_code == 200
        assert api_client.post("/api/download/resume-all").status_code == 200
        scheduler.pause.assert_awaited_once_with(11)
        scheduler.resume.assert_awaited_once_with(11)
        scheduler.pause_all.assert_awaited_once_with()
        scheduler.resume_all.assert_awaited_once_with()

    def test_retry_and_delete_task_item_lifecycle(self, api_client, memory_db):
        """单项重试清理状态，删除最后一项时同步删除父任务。"""
        task_id = ctx.task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="source",
                status="failed",
                download_dir="C:/Downloads",
            )
        )
        item_id = ctx.task_item_repo.create(
            TaskItem(
                id=None,
                task_id=task_id,
                aweme_id="failed-1",
                url="https://example.com/file.mp4",
                type="video",
                status="failed",
                downloaded_bytes=10,
                total_bytes=20,
                retry_count=2,
                fail_reason="network",
                local_path="C:/Downloads/file.mp4",
            )
        )

        response = api_client.post(f"/api/download/retry/{item_id}")
        assert response.status_code == 200
        retried = ctx.task_item_repo.get(item_id)
        assert retried is not None
        assert retried.status == "pending"
        assert retried.downloaded_bytes == 0
        assert retried.total_bytes == 0
        assert retried.fail_reason is None
        assert retried.local_path is None
        ctx.scheduler.add_task_items.assert_called_once()

        assert api_client.delete(f"/api/download/tasks/items/{item_id}").status_code == 200
        assert ctx.task_item_repo.get(item_id) is None
        assert ctx.task_repo.get(task_id) is None
        assert api_client.delete("/api/download/tasks/items/9999").status_code == 404


class TestTaskItemProgress:
    """任务项进度 API 测试。"""

    def test_completed_item_returns_100_progress(self, api_client, memory_db):
        """完成任务项 API 返回 progress=100。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)

        tid = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="x",
                status="downloading",
                download_dir="/tmp",
            )
        )
        item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="aw1",
                url="http://x/1",
                type="video",
                status="completed",
                total_bytes=0,
                downloaded_bytes=0,
            )
        )

        resp = api_client.get(f"/api/download/tasks/{tid}/items")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["status"] == "completed"
        assert data[0]["progress"] == 100.0

    def test_downloading_item_progress_from_bytes(self, api_client, memory_db):
        """下载中任务项 progress 由字节数计算。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)

        tid = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="x",
                status="downloading",
                download_dir="/tmp",
            )
        )
        item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="aw1",
                url="http://x/1",
                type="video",
                status="downloading",
                total_bytes=200,
                downloaded_bytes=150,
            )
        )

        resp = api_client.get(f"/api/download/tasks/{tid}/items")
        assert resp.status_code == 200
        data = resp.json()
        assert data[0]["progress"] == 75.0


class TestRetryAllFailed:
    """全部失败重试 API 测试。"""

    def test_retries_all_failed_items_and_preserves_active_items(self, api_client, memory_db):
        """全部失败项重置并入队，进行中的任务保持不变。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)

        tid = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="x",
                status="failed",
                download_dir="/tmp",
            )
        )
        failed_ids = [
            item_repo.create(
                TaskItem(
                    id=None,
                    task_id=tid,
                    aweme_id=f"failed-{i}",
                    url=f"http://x/{i}",
                    type="video",
                    status="failed",
                    downloaded_bytes=100,
                    total_bytes=200,
                    fail_reason="网络错误",
                    local_path="/tmp/file.part",
                )
            )
            for i in range(2)
        ]
        active_id = item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="active",
                url="http://x/active",
                type="video",
                status="downloading",
                downloaded_bytes=50,
                total_bytes=100,
            )
        )

        resp = api_client.post("/api/download/retry-all")

        assert resp.status_code == 200
        assert resp.json()["retried_count"] == 2
        for item_id in failed_ids:
            item = item_repo.get(item_id)
            assert item.status == "pending"
            assert item.downloaded_bytes == 0
            assert item.total_bytes == 0
            assert item.fail_reason is None
            assert item.local_path is None
        active = item_repo.get(active_id)
        assert active.status == "downloading"

        assert ctx.scheduler.add_task_items.call_count == 1
        queued_items = ctx.scheduler.add_task_items.call_args.args[0]
        assert {item.id for item in queued_items} == set(failed_ids)

    def test_retry_all_with_no_failed_items_returns_zero(self, api_client, memory_db):
        """没有失败项时不入队并返回 0。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)
        tid = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="x",
                status="downloading",
                download_dir="/tmp",
            )
        )
        item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="active",
                url="http://x/active",
                type="video",
                status="downloading",
            )
        )

        resp = api_client.post("/api/download/retry-all")

        assert resp.status_code == 200
        assert resp.json()["retried_count"] == 0
        assert "没有失败任务" in resp.json()["message"]


class TestClearCompleted:
    """清空已完成 API 测试。"""

    def test_clear_only_removes_completed_items(self, api_client, memory_db):
        """清空只删除已完成项，保留进行中/失败项。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)

        tid = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="x",
                status="downloading",
                download_dir="/tmp",
            )
        )
        completed_id = item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="c1",
                url="http://x/c1",
                type="video",
                status="completed",
            )
        )
        downloading_id = item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="d1",
                url="http://x/d1",
                type="video",
                status="downloading",
            )
        )
        failed_id = item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="f1",
                url="http://x/f1",
                type="video",
                status="failed",
            )
        )

        resp = api_client.post("/api/download/clear-completed")
        assert resp.status_code == 200

        assert item_repo.get(completed_id) is None
        assert item_repo.get(downloading_id) is not None
        assert item_repo.get(failed_id) is not None

    def test_clear_except_active_keeps_running_and_local_files(
        self, api_client, memory_db, tmp_path
    ):
        """新「清空」接口清理完成/失败/暂停，保留排队/下载中/合并中，且不删本地成品。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)
        local_file = tmp_path / "done.mp4"
        local_file.write_bytes(b"video-bytes")

        tid = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="x",
                status="downloading",
                download_dir=str(tmp_path),
            )
        )
        ids = {}
        for st in ("completed", "failed", "paused", "pending", "downloading", "processing"):
            ids[st] = item_repo.create(
                TaskItem(
                    id=None,
                    task_id=tid,
                    aweme_id=f"a-{st}",
                    url=f"http://x/{st}",
                    type="video",
                    status=st,
                    local_path=str(local_file) if st == "completed" else None,
                )
            )

        resp = api_client.post("/api/download/clear")
        assert resp.status_code == 200
        assert resp.json()["cleared_count"] == 3

        assert item_repo.get(ids["completed"]) is None
        assert item_repo.get(ids["failed"]) is None
        assert item_repo.get(ids["paused"]) is None
        assert item_repo.get(ids["pending"]) is not None
        assert item_repo.get(ids["downloading"]) is not None
        assert item_repo.get(ids["processing"]) is not None
        # 本地已下载成品文件不被删除
        assert local_file.is_file()
        assert local_file.read_bytes() == b"video-bytes"

    def test_clear_except_active_deletes_empty_parent_tasks(self, api_client, memory_db):
        """全部可清记录删掉后空父任务一并清理，部分保留的父任务统计同步更新。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)
        t1 = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="t1",
                status="completed",
                download_dir="/tmp",
            )
        )
        item_repo.create(
            TaskItem(
                id=None,
                task_id=t1,
                aweme_id="c1",
                url="http://x/1",
                type="video",
                status="completed",
            )
        )
        t2 = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="t2",
                status="completed",
                total_items=2,
                completed_items=2,
                download_dir="/tmp",
            )
        )
        item_repo.create(
            TaskItem(
                id=None,
                task_id=t2,
                aweme_id="c2",
                url="http://x/2",
                type="video",
                status="completed",
            )
        )
        item_repo.create(
            TaskItem(
                id=None,
                task_id=t2,
                aweme_id="d2",
                url="http://x/3",
                type="video",
                status="downloading",
            )
        )

        resp = api_client.post("/api/download/clear")
        assert resp.status_code == 200
        assert task_repo.get(t1) is None
        parent2 = task_repo.get(t2)
        assert parent2 is not None
        assert parent2.total_items == 1
        assert parent2.completed_items == 0

    def test_clear_completed_does_not_block_other_items(self, api_client, memory_db):
        """清空完成后进行中项状态和进度不变。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)

        tid = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="x",
                status="downloading",
                download_dir="/tmp",
            )
        )
        downloading_id = item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="d1",
                url="http://x/d1",
                type="video",
                status="downloading",
                total_bytes=100,
                downloaded_bytes=97,
            )
        )
        item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="c1",
                url="http://x/c1",
                type="video",
                status="completed",
            )
        )

        resp = api_client.post("/api/download/clear-completed")
        assert resp.status_code == 200

        item = item_repo.get(downloading_id)
        assert item.status == "downloading"
        assert item.downloaded_bytes == 97
        assert item.total_bytes == 100


class TestVerifyCompletedFiles:
    """文件校验 API 测试。"""

    def test_verify_all_files_exist(self, api_client, memory_db):
        """所有文件存在时校验通过，无 missing_items。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)

        tid = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="x",
                status="completed",
                download_dir="/tmp",
            )
        )
        # 创建一个临时文件用于校验
        with tempfile.NamedTemporaryFile(delete=False, suffix=".mp4") as f:
            f.write(b"fake video content")
            temp_path = f.name

        try:
            item_repo.create(
                TaskItem(
                    id=None,
                    task_id=tid,
                    aweme_id="v1",
                    url="http://x/v1",
                    type="video",
                    status="completed",
                    local_path=temp_path,
                )
            )

            resp = api_client.post("/api/download/verify")
            assert resp.status_code == 200
            data = resp.json()
            assert data["verified_count"] == 1
            assert data["missing_count"] == 0
            assert data["missing_items"] == []
        finally:
            os.unlink(temp_path)

    def test_verify_file_missing(self, api_client, memory_db):
        """文件不存在时标记为 missing 并置为 failed。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)

        tid = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="x",
                status="completed",
                download_dir="/tmp",
            )
        )
        item_id = item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="v1",
                url="http://x/v1",
                type="video",
                status="completed",
                local_path="C:/nonexistent/path/file.mp4",
            )
        )

        resp = api_client.post("/api/download/verify")
        assert resp.status_code == 200
        data = resp.json()
        assert data["verified_count"] == 1
        assert data["missing_count"] == 1
        assert len(data["missing_items"]) == 1
        assert data["missing_items"][0]["id"] == item_id

        # 验证状态已更新为 failed
        item = item_repo.get(item_id)
        assert item.status == "failed"
        assert "文件不存在" in (item.fail_reason or "")

    def test_verify_with_normalized_path(self, api_client, memory_db):
        """路径规范化后能找到文件（混合正反斜杠路径）。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)

        tid = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="x",
                status="completed",
                download_dir="/tmp",
            )
        )
        # 创建临时文件
        with tempfile.NamedTemporaryFile(delete=False, suffix=".mp4") as f:
            f.write(b"fake video content")
            temp_path = f.name

        try:
            # 用反斜杠路径存储（Windows 常见问题）
            win_style_path = temp_path.replace("/", "\\")
            item_repo.create(
                TaskItem(
                    id=None,
                    task_id=tid,
                    aweme_id="v1",
                    url="http://x/v1",
                    type="video",
                    status="completed",
                    local_path=win_style_path,
                )
            )

            resp = api_client.post("/api/download/verify")
            assert resp.status_code == 200
            data = resp.json()
            assert data["verified_count"] == 1
            assert data["missing_count"] == 0
            assert data["missing_items"] == []
        finally:
            os.unlink(temp_path)

    def test_verify_empty_local_path(self, api_client, memory_db):
        """local_path 为空时标记为 missing。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)

        tid = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="x",
                status="completed",
                download_dir="/tmp",
            )
        )
        item_id = item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="v1",
                url="http://x/v1",
                type="video",
                status="completed",
                local_path=None,
            )
        )

        resp = api_client.post("/api/download/verify")
        assert resp.status_code == 200
        data = resp.json()
        assert data["verified_count"] == 1
        assert data["missing_count"] == 1

        item = item_repo.get(item_id)
        assert item.status == "failed"

    def test_verify_empty_completed_list(self, api_client, memory_db):
        """没有 completed 项时返回 0 计数。"""
        resp = api_client.post("/api/download/verify")
        assert resp.status_code == 200
        data = resp.json()
        assert data["verified_count"] == 0
        assert data["missing_count"] == 0
        assert data["missing_items"] == []

    def test_verify_only_checks_completed_items(self, api_client, memory_db):
        """只校验 completed 状态项，不检查其他状态。"""
        task_repo = TaskRepository(memory_db)
        item_repo = TaskItemRepository(memory_db)

        tid = task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="x",
                status="downloading",
                download_dir="/tmp",
            )
        )
        item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="d1",
                url="http://x/d1",
                type="video",
                status="downloading",
                local_path="C:/nonexistent/path/file.mp4",
            )
        )
        item_repo.create(
            TaskItem(
                id=None,
                task_id=tid,
                aweme_id="f1",
                url="http://x/f1",
                type="video",
                status="failed",
                local_path="C:/nonexistent/path/file.mp4",
            )
        )

        resp = api_client.post("/api/download/verify")
        assert resp.status_code == 200
        data = resp.json()
        assert data["verified_count"] == 0
        assert data["missing_count"] == 0


class TestStartDownloadValidation:
    """审计 P0-3：download_dir 严格一致校验 + URL scheme 校验。"""

    def _payload(self, **overrides):
        payload = {
            "source_type": "single",
            "items": [
                {
                    "aweme_id": "a1",
                    "type": "video",
                    "no_watermark_url": "https://example.com/v.mp4",
                }
            ],
        }
        payload.update(overrides)
        return payload

    def test_download_dir_mismatch_rejected(self, api_client):
        """download_dir 与配置目录不一致 → 400（封堵任意路径写）。"""
        ctx.config_repo.set("download_dir", tempfile.gettempdir())
        resp = api_client.post(
            "/api/download/start",
            json=self._payload(download_dir="C:/Evil/Startup"),
        )
        assert resp.status_code == 400
        assert "下载目录" in resp.json()["detail"]

    def test_download_dir_matching_accepted(self, api_client):
        """download_dir 与配置目录一致（含尾部分隔符差异）→ 放行。"""
        base = tempfile.gettempdir()
        ctx.config_repo.set("download_dir", base)
        resp = api_client.post(
            "/api/download/start",
            json=self._payload(download_dir=base + os.sep),
        )
        assert resp.status_code == 200

    def test_missing_config_falls_back_to_default_dir(self, api_client):
        """配置缺失时回退内置默认目录（订阅流程依赖）。"""
        ctx.config_repo.set("download_dir", "")
        resp = api_client.post("/api/download/start", json=self._payload())
        assert resp.status_code == 200

    def test_non_http_url_rejected(self, api_client):
        """file:// 或非 http(s) 直链 → 400。"""
        ctx.config_repo.set("download_dir", tempfile.gettempdir())
        resp = api_client.post(
            "/api/download/start",
            json=self._payload(
                items=[
                    {
                        "aweme_id": "a1",
                        "type": "video",
                        "no_watermark_url": "file:///C:/evil.bat",
                    }
                ]
            ),
        )
        assert resp.status_code == 400
        assert "非法下载地址" in resp.json()["detail"]

    def test_invalid_audio_url_rejected(self, api_client):
        """DASH 音频流地址同样校验。"""
        ctx.config_repo.set("download_dir", tempfile.gettempdir())
        resp = api_client.post(
            "/api/download/start",
            json=self._payload(
                items=[
                    {
                        "bvid": "BV1xx",
                        "cid": 1,
                        "type": "video",
                        "url": "https://example.com/v.m4s",
                        "audio_url": "file:///C:/evil.m4s",
                    }
                ]
            ),
        )
        assert resp.status_code == 400


class TestExtensionWhitelist:
    """审计 P0-3/M7：_extract_extension 仅采用白名单扩展名。"""

    def test_whitelisted_extensions_adopted(self):
        from downloader.downloader import Downloader

        assert Downloader._extract_extension("https://cd.com/v.mp4", "video") == ".mp4"
        assert Downloader._extract_extension("https://cd.com/v.m4s", "video") == ".m4s"
        assert Downloader._extract_extension("https://cd.com/i.webp", "image_set") == ".webp"

    def test_unsafe_extensions_rejected(self):
        from downloader.downloader import Downloader

        for ext in (".bat", ".exe", ".url", ".com", ".js", ".m3u8", ".mpd", ".html"):
            assert Downloader._extract_extension(f"https://evil.com/x{ext}", "video") == ".mp4"

    def test_no_suffix_defaults(self):
        from downloader.downloader import Downloader

        assert Downloader._extract_extension("https://cd.com/video?id=1", "video") == ".mp4"
        assert Downloader._extract_extension("https://cd.com/img?id=1", "image_set") == ".jpg"

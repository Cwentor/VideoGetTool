"""下载进度回跳、分片断点续传与服务稳定性回归测试（2026-12-25 测试问题修复）。

覆盖：
- 分片续传把磁盘已有字节计入初始进度，进度单调不回退
- 已完成分片续传直接跳过，不发非法 Range
- 分片失败保留 .part.{i} 断点文件，不整段重下
- 临时分片清理失败不影响已合并成品
- _merge_segments 抛 SystemExit 等非 Exception 异常不会逃逸打断事件循环
- Scheduler._run_download 兜底 BaseException，单项异常不拖垮整个服务
- completed 状态发出 completed 进度，避免前端卡在 downloading 状态
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import respx

from app.database import get_memory_connection
from app.models import Task, TaskItem
from app.repositories import TaskItemRepository, TaskRepository
from downloader.downloader import Downloader
from downloader.progress_reporter import ProgressReporter
from downloader.scheduler import Scheduler

URL = "https://cdn.example.com/video.mp4"


def _make_env(tmp_path: Path) -> tuple[Downloader, TaskItem, MagicMock]:
    conn = get_memory_connection()
    task_id = TaskRepository(conn).create(
        Task(
            id=None,
            source_type="single",
            source_url="https://www.douyin.com/video/1",
            status="pending",
            total_items=1,
            download_dir=str(tmp_path),
        )
    )
    item_repo = TaskItemRepository(conn)
    item_id = item_repo.create(
        TaskItem(
            id=None,
            task_id=task_id,
            aweme_id=f"aweme_{task_id}",
            url=URL,
            title="测试视频",
            author="作者",
            type="video",
            status="downloading",
        )
    )
    item = item_repo.get(item_id)
    assert item is not None

    reporter = MagicMock(spec=ProgressReporter)
    http_client = httpx.AsyncClient()
    import asyncio

    dl = Downloader(
        reporter,
        http_client,
        asyncio.Semaphore(4),
        conn,
    )
    return dl, item, reporter


def _range_handler(data: bytes, fail_range_start: int | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("Range", "")
        start_s, end_s = rng.replace("bytes=", "").split("-")
        start, end = int(start_s), int(end_s)
        if fail_range_start is not None and start == fail_range_start:
            return httpx.Response(500)
        chunk = data[start : end + 1]
        return httpx.Response(206, content=chunk, headers={"Content-Length": str(len(chunk))})

    return handler


class TestSegmentedResumeAndStability:
    @respx.mock
    async def test_resume_counts_existing_part_bytes_monotonically(self, tmp_path: Path) -> None:
        total = 4 * 1024 * 1024  # 4MB → 2 个分片，每片 2MB
        data = bytes(i % 251 for i in range(total))
        seg_len = total // 2
        final_path = tmp_path / "video.mp4"

        # 预置两个分片各下载了一部分
        Path(str(final_path) + ".part.0").write_bytes(data[: seg_len // 2])
        Path(str(final_path) + ".part.1").write_bytes(data[seg_len : seg_len + seg_len // 4])
        expected_initial = seg_len // 2 + seg_len // 4

        respx.get(URL).mock(side_effect=_range_handler(data))
        dl, item, reporter = _make_env(tmp_path)
        try:
            result = await dl._download_segmented(item, URL, final_path, total)
            assert result.success is True
            assert final_path.read_bytes() == data

            calls = reporter.update.call_args_list
            values = [c.args[1] for c in calls]
            assert values[0] == expected_initial
            # 普通进度单调不回退（最后一笔是 _mark_status 的 completed）
            non_terminal = [c.args[1] for c in calls if c.kwargs.get("status") != "completed"]
            assert all(v >= expected_initial for v in non_terminal)
            assert non_terminal == sorted(non_terminal)
            assert calls[-1].kwargs.get("status") == "completed"

            row = dl._conn.execute(
                "SELECT status, downloaded_bytes FROM task_items WHERE id=?", (item.id,)
            ).fetchone()
            assert row["status"] == "completed"
            assert row["downloaded_bytes"] == total
        finally:
            await dl._http_client.aclose()

    @respx.mock
    async def test_completed_segment_skips_http_request(self, tmp_path: Path) -> None:
        data = b"1234567890"
        part = tmp_path / "video.part.0"
        part.write_bytes(data)
        route = respx.get(URL).mock(return_value=httpx.Response(500))
        dl, _, _ = _make_env(tmp_path)
        try:
            on_chunk = MagicMock()
            got = await dl._download_segment(URL, part, 0, len(data) - 1, on_chunk)
            assert got == len(data)
            assert route.call_count == 0
            on_chunk.assert_not_called()
        finally:
            await dl._http_client.aclose()

    @respx.mock
    async def test_failed_segment_keeps_partial_files_and_chinese_reason(
        self, tmp_path: Path
    ) -> None:
        total = 4 * 1024 * 1024  # 2 个分片
        seg_len = total // 2
        data = b"x" * total
        respx.get(URL).mock(side_effect=_range_handler(data, fail_range_start=0))
        dl, item, _ = _make_env(tmp_path)
        try:
            with pytest.MonkeyPatch.context() as mp:
                mp.setattr("downloader.downloader.asyncio.sleep", AsyncMock())
                result = await dl._download_segmented(
                    item, URL, tmp_path / "video.mp4", total
                )
            assert result.success is False
            assert "分片" in result.error
            # 第 2 个分片已下载完成，保留在磁盘供下次续传，不被整段清空
            part1 = Path(str(tmp_path / "video.mp4") + ".part.1")
            assert part1.exists()
            assert part1.stat().st_size == seg_len

            row = dl._conn.execute(
                "SELECT status, fail_reason, downloaded_bytes FROM task_items WHERE id=?",
                (item.id,),
            ).fetchone()
            assert row["status"] == "failed"
            assert row["fail_reason"].startswith("分片下载失败")
            assert row["downloaded_bytes"] == seg_len
        finally:
            await dl._http_client.aclose()

    @respx.mock
    async def test_unlink_failure_does_not_fail_merged_download(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        total = 4 * 1024 * 1024
        data = b"y" * total
        respx.get(URL).mock(side_effect=_range_handler(data))
        dl, item, _ = _make_env(tmp_path)

        original_unlink = Path.unlink

        def flaky_unlink(self: Path, *args, **kwargs):
            if ".part." in self.name:
                raise PermissionError("模拟文件被占用，清理失败")
            return original_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", flaky_unlink)
        try:
            final_path = tmp_path / "video.mp4"
            result = await dl._download_segmented(item, URL, final_path, total)
            assert result.success is True
            assert final_path.exists()
            assert final_path.stat().st_size == total
        finally:
            await dl._http_client.aclose()

    async def test_merge_systemexit_is_contained_and_marks_failed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """复现线上 SystemExit(1) 打挂事件循环的问题：现在必须转为普通失败返回。"""
        total = 2 * 1024 * 1024
        dl, item, _ = _make_env(tmp_path)

        # 直接预置完整分片文件，跳过网络下载，聚焦合并阶段抛 SystemExit
        seg_len = total
        Path(str(tmp_path / "video.mp4") + ".part.0").write_bytes(b"a" * seg_len)

        def raise_system_exit(*args, **kwargs):
            raise SystemExit(1)

        monkeypatch.setattr(dl, "_merge_segments", raise_system_exit)
        try:
            result = await dl._download_segmented(
                item, URL, tmp_path / "video.mp4", total
            )
            assert result.success is False
            row = dl._conn.execute(
                "SELECT status, fail_reason FROM task_items WHERE id=?", (item.id,)
            ).fetchone()
            assert row["status"] == "failed"
            assert "下载中断" in row["fail_reason"]
        finally:
            await dl._http_client.aclose()

    async def test_scheduler_run_download_survives_base_exception(
        self, tmp_path: Path
    ) -> None:
        conn = get_memory_connection()
        task_id = TaskRepository(conn).create(
            Task(
                id=None,
                source_type="single",
                source_url="s",
                status="pending",
                total_items=1,
                download_dir=str(tmp_path),
            )
        )
        item_repo = TaskItemRepository(conn)
        item_id = item_repo.create(
            TaskItem(
                id=None,
                task_id=task_id,
                aweme_id="a_sys",
                url=URL,
                type="video",
                status="downloading",
            )
        )
        item = item_repo.get(item_id)
        assert item is not None

        on_failed = MagicMock()
        scheduler = Scheduler(conn, max_concurrent=2, on_item_failed=on_failed)
        scheduler._downloader.download = AsyncMock(side_effect=SystemExit(1))
        try:
            # 不允许 SystemExit 逃逸打断 asyncio 事件循环
            await scheduler._run_download(item)
            assert item_repo.get(item_id).status == "failed"
            assert "下载" in item_repo.get(item_id).fail_reason
            on_failed.assert_called_once()
        finally:
            await scheduler._http_client.aclose()

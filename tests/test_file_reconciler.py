"""已完成文件自动核对（替代手动“校验文件”按钮）测试。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.models import Task, TaskItem
from app.repositories import TaskItemRepository, TaskRepository
from backend.services import file_reconciler
from backend.state import ctx


@pytest.fixture
def repos(memory_db, monkeypatch):
    task_repo = TaskRepository(memory_db)
    item_repo = TaskItemRepository(memory_db)
    monkeypatch.setattr(ctx, "task_repo", task_repo, raising=False)
    monkeypatch.setattr(ctx, "task_item_repo", item_repo, raising=False)
    monkeypatch.setattr(ctx, "conn", memory_db, raising=False)
    broadcast = AsyncMock()
    import backend.api.ws as ws_router

    monkeypatch.setattr(ws_router.manager, "broadcast", broadcast)
    return task_repo, item_repo, broadcast


def _make_completed_task(task_repo, item_repo, tmp_path: Path, items):
    task_id = task_repo.create(
        Task(
            id=None,
            source_type="single",
            source_url="https://example.com/src",
            status="completed",
            total_items=len(items),
            completed_items=len(items),
            download_dir=str(tmp_path),
        )
    )
    ids = []
    for spec in items:
        ids.append(
            item_repo.create(
                TaskItem(
                    id=None,
                    task_id=task_id,
                    aweme_id=spec["aweme_id"],
                    url="https://example.com/v",
                    title=spec.get("title", spec["aweme_id"]),
                    type=spec.get("type", "video"),
                    status="completed",
                    total_bytes=spec.get("total_bytes", 10),
                    downloaded_bytes=spec.get("total_bytes", 10),
                    local_path=spec.get("local_path"),
                )
            )
        )
    return task_id, ids


class TestReconcileCompletedFiles:
    async def test_missing_video_marked_failed_and_parent_synced(
        self, repos, tmp_path
    ):
        task_repo, item_repo, broadcast = repos
        exist_file = tmp_path / "exist.mp4"
        exist_file.write_bytes(b"x" * 10)
        task_id, ids = _make_completed_task(
            task_repo,
            item_repo,
            tmp_path,
            [
                {"aweme_id": "keep", "local_path": str(exist_file)},
                {"aweme_id": "gone", "local_path": str(tmp_path / "gone.mp4")},
            ],
        )

        result = await file_reconciler.reconcile_completed_files()

        assert result["verified_count"] == 2
        assert result["missing_count"] == 1
        assert result["missing_items"][0]["aweme_id"] == "gone"
        assert item_repo.get(ids[0]).status == "completed"
        missing_item = item_repo.get(ids[1])
        assert missing_item.status == "failed"
        assert "重新下载" in missing_item.fail_reason

        task = task_repo.get(task_id)
        assert task.completed_items == 1
        assert task.status == "failed"
        # 再次执行幂等，不重复报错
        result2 = await file_reconciler.reconcile_completed_files()
        assert result2["missing_count"] == 0
        # 广播只针对新发现的缺失项：第一轮 1 次，第二轮幂等不再广播
        assert broadcast.await_count == 1
        payload = broadcast.await_args.args[0]
        assert payload["type"] == "progress"
        assert payload["updates"][0]["status"] == "failed"
        assert "重新下载" in payload["updates"][0]["fail_reason"]

    async def test_all_missing_marks_parent_task_failed(self, repos, tmp_path):
        task_repo, item_repo, _ = repos
        task_id, _ = _make_completed_task(
            task_repo,
            item_repo,
            tmp_path,
            [{"aweme_id": "gone", "local_path": str(tmp_path / "none.mp4")}],
        )
        await file_reconciler.reconcile_completed_files()
        task = task_repo.get(task_id)
        assert task.completed_items == 0
        assert task.status == "failed"

    async def test_image_set_directory_not_false_positive(self, repos, tmp_path):
        """图集 local_path 是目录：目录内有非空图片时不应误判失败；空目录/缺失才标失败。"""
        task_repo, item_repo, _ = repos
        album_dir = tmp_path / "album_ok"
        album_dir.mkdir()
        (album_dir / "01.jpg").write_bytes(b"img")
        empty_dir = tmp_path / "album_empty"
        empty_dir.mkdir()

        _, ids = _make_completed_task(
            task_repo,
            item_repo,
            tmp_path,
            [
                {
                    "aweme_id": "ok",
                    "type": "image_set",
                    "local_path": str(album_dir),
                },
                {
                    "aweme_id": "empty",
                    "type": "image_set",
                    "local_path": str(empty_dir),
                },
                {
                    "aweme_id": "gone",
                    "type": "image_set",
                    "local_path": str(tmp_path / "album_gone"),
                },
            ],
        )

        result = await file_reconciler.reconcile_completed_files()
        assert result["missing_count"] == 2
        assert item_repo.get(ids[0]).status == "completed"
        assert item_repo.get(ids[1]).status == "failed"
        assert item_repo.get(ids[2]).status == "failed"

    async def test_repo_unavailable_returns_empty(self, monkeypatch):
        monkeypatch.setattr(ctx, "task_item_repo", None, raising=False)
        result = await file_reconciler.reconcile_completed_files()
        assert result == {"verified_count": 0, "missing_count": 0, "missing_items": []}

    async def test_legacy_verify_endpoint_delegates(self, repos, tmp_path):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from backend.api.download import router

        _, item_repo, _ = repos
        task_repo = ctx.task_repo
        _make_completed_task(
            task_repo,
            item_repo,
            tmp_path,
            [{"aweme_id": "gone", "local_path": str(tmp_path / "none.mp4")}],
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/download")
        client = TestClient(app)
        resp = client.post("/api/download/verify")
        assert resp.status_code == 200
        data = resp.json()
        assert data["verified_count"] == 1
        assert data["missing_count"] == 1

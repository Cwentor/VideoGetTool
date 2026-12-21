"""抖音迁移相关 API 测试：合集展开、元数据导出、入队字段与产物清理。"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models import Metadata, Task, TaskItem
from app.repositories import (
    ConfigRepository,
    CookieRepository,
    MetadataRepository,
    TaskItemRepository,
    TaskRepository,
)
from backend.state import ctx
from crawlers.douyin.url_parser import ParsedURL
from crawlers.video_parser import VideoInfo

VALID_ID = "7000000000000000001"
VALID_ID_2 = "7000000000000000002"
VALID_MIX = "7000000000000000003"


def _video_info(aweme_id: str = VALID_ID, kind: str = "video") -> VideoInfo:
    if kind == "image_set":
        return VideoInfo(
            aweme_id=aweme_id,
            type="image_set",
            title="图集",
            author="作者",
            author_sec_id="sec_author",
            duration=None,
            cover_url="https://p.example.com/cover.jpg",
            no_watermark_url=None,
            image_urls=["https://p.example.com/1.jpg", "https://p.example.com/2.jpg"],
            publish_time="2024-01-01T00:00:00Z",
            like_count=1,
            comment_count=2,
            share_count=3,
            collect_count=4,
            tags=["图集"],
            raw_json={
                "aweme_id": aweme_id,
                "desc": "图集",
                "images": [{"url_list": ["https://p.example.com/1.jpg"]}],
            },
            item_video_urls=["", ""],
            item_types=["image", "image"],
        )
    return VideoInfo(
        aweme_id=aweme_id,
        type=kind,
        title="视频标题",
        author="作者",
        author_sec_id="sec_author",
        duration="15s",
        cover_url="https://p.example.com/cover.jpg",
        no_watermark_url=f"https://v.example.com/{aweme_id}.mp4",
        watermark_url=f"https://v.example.com/{aweme_id}-wm.mp4",
        image_urls=[],
        publish_time="2024-01-01T00:00:00Z",
        like_count=5,
        comment_count=6,
        share_count=7,
        collect_count=8,
        tags=["标签"],
        raw_json={
            "aweme_id": aweme_id,
            "desc": "视频标题",
            "author": {"nickname": "作者", "sec_uid": "sec_author"},
            "statistics": {"digg_count": 5},
        },
    )


@pytest.fixture
def api_env(memory_db, tmp_path):
    previous = {}
    fields = (
        "conn",
        "task_repo",
        "task_item_repo",
        "cookie_repo",
        "config_repo",
        "metadata_repo",
        "scheduler",
        "url_parser",
        "video_parser",
        "mix_crawler",
    )
    for field in fields:
        previous[field] = getattr(ctx, field)
    ctx.conn = memory_db
    ctx.task_repo = TaskRepository(memory_db)
    ctx.task_item_repo = TaskItemRepository(memory_db)
    ctx.cookie_repo = CookieRepository(memory_db)
    ctx.config_repo = ConfigRepository(memory_db)
    ctx.metadata_repo = MetadataRepository(memory_db)
    ctx.config_repo.set("download_dir", str(tmp_path))
    ctx.scheduler = MagicMock()
    ctx.url_parser = MagicMock()
    ctx.url_parser.parse = AsyncMock()
    ctx.video_parser = MagicMock()
    ctx.video_parser.parse_video = AsyncMock()
    ctx.mix_crawler = MagicMock()
    app = FastAPI()
    from backend.api import crawler as crawler_router
    from backend.api import download as download_router

    app.include_router(crawler_router.router, prefix="/api/crawler")
    app.include_router(download_router.router, prefix="/api/download")
    client = TestClient(app)
    try:
        yield client, memory_db, tmp_path
    finally:
        for field, value in previous.items():
            setattr(ctx, field, value)


class TestParseMixExpansion:
    def test_mix_expands_to_all_items(self, api_env) -> None:
        client, _, _ = api_env
        mix_url = f"https://www.douyin.com/collection/{VALID_MIX}"
        ctx.url_parser.parse.return_value = ParsedURL(
            type="mix",
            url=mix_url,
            aweme_id=None,
            sec_user_id=None,
            original_text=mix_url,
            mix_id=VALID_MIX,
        )

        async def _items(mix_id, cookie):
            yield _video_info(VALID_ID)
            yield _video_info(VALID_ID_2, "image_set")

        ctx.mix_crawler.fetch_mix_items = MagicMock(side_effect=_items)
        response = client.post("/api/crawler/parse", json={"urls": [mix_url]})
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 2
        assert data[0]["aweme_id"] == VALID_ID
        assert data[0]["watermark_url"].endswith("-wm.mp4")
        assert data[0]["raw_json"]["aweme_id"] == VALID_ID
        assert data[1]["type"] == "image_set"
        assert data[1]["url"] == f"https://www.douyin.com/note/{VALID_ID_2}"
        assert data[1]["no_watermark_url"] is None

    def test_empty_mix_returns_error_item(self, api_env) -> None:
        client, _, _ = api_env
        mix_url = f"https://www.douyin.com/mix/{VALID_MIX}"
        ctx.url_parser.parse.return_value = ParsedURL(
            type="mix",
            url=mix_url,
            aweme_id=None,
            sec_user_id=None,
            original_text=mix_url,
            mix_id=VALID_MIX,
        )

        async def _empty(mix_id, cookie):
            if False:
                yield _video_info()

        ctx.mix_crawler.fetch_mix_items = MagicMock(side_effect=_empty)
        data = client.post("/api/crawler/parse", json={"urls": [mix_url]}).json()
        assert len(data) == 1
        assert "合集为空" in data[0]["error"]

    def test_mix_without_crawler_reports_error(self, api_env) -> None:
        client, _, _ = api_env
        ctx.mix_crawler = None
        mix_url = f"https://www.douyin.com/collection/{VALID_MIX}"
        ctx.url_parser.parse.return_value = ParsedURL(
            type="mix",
            url=mix_url,
            aweme_id=None,
            sec_user_id=None,
            original_text=mix_url,
            mix_id=VALID_MIX,
        )
        data = client.post("/api/crawler/parse", json={"urls": [mix_url]}).json()
        assert "未就绪" in data[0]["error"]

    def test_preview_mix_returns_hint(self, api_env) -> None:
        client, _, _ = api_env
        mix_url = f"https://www.douyin.com/collection/{VALID_MIX}"
        ctx.url_parser.parse.return_value = ParsedURL(
            type="mix",
            url=mix_url,
            aweme_id=None,
            sec_user_id=None,
            original_text=mix_url,
            mix_id=VALID_MIX,
        )
        data = client.post("/api/crawler/preview", params={"url": mix_url}).json()
        assert "批量解析" in data["error"]


class TestEnqueueAndMetadata:
    def _payload(self, **item_overrides) -> dict:
        raw = {
            "aweme_id": VALID_ID,
            "desc": "视频标题",
            "author": {"nickname": "作者", "sec_uid": "sec_author"},
            "statistics": {"digg_count": 9},
            "text_extra": [{"hashtag_name": "t"}],
        }
        item = {
            "url": "https://www.douyin.com/video/7000000000000000001",
            "title": "视频标题",
            "author": "作者",
            "author_sec_id": "sec_author",
            "type": "video",
            "aweme_id": VALID_ID,
            "no_watermark_url": "https://v.example.com/clean.mp4",
            "watermark_url": "https://v.example.com/wm.mp4",
            "raw_json": raw,
        }
        item.update(item_overrides)
        return {"source_type": "batch", "items": [item]}

    def test_enqueue_stores_fallback_and_metadata(self, api_env) -> None:
        client, _, _ = api_env
        response = client.post("/api/download/start", json=self._payload())
        assert response.status_code == 200
        task_id = response.json()["task_id"]
        items = ctx.task_item_repo.get_by_task(task_id)
        assert len(items) == 1
        assert items[0].url == "https://v.example.com/clean.mp4"
        assert items[0].fallback_url == "https://v.example.com/wm.mp4"
        metadata = ctx.metadata_repo.get_by_task_item(items[0].id)
        assert metadata is not None
        assert metadata.title == "视频标题"
        assert metadata.author_uid == "sec_author"
        assert json.loads(metadata.tags) == ["t"]
        assert json.loads(metadata.raw_json)["aweme_id"] == VALID_ID

    def test_watermark_only_becomes_primary(self, api_env) -> None:
        client, _, _ = api_env
        payload = self._payload(no_watermark_url=None)
        task_id = client.post("/api/download/start", json=payload).json()["task_id"]
        item = ctx.task_item_repo.get_by_task(task_id)[0]
        assert item.url == "https://v.example.com/wm.mp4"
        assert item.fallback_url == ""

    def test_missing_urls_triggers_detail_reparse(self, api_env) -> None:
        client, _, _ = api_env
        ctx.video_parser.parse_video.return_value = _video_info(VALID_ID)
        payload = self._payload(
            no_watermark_url=None,
            watermark_url=None,
            raw_json=None,
            title=None,
            author=None,
        )
        task_id = client.post("/api/download/start", json=payload).json()["task_id"]
        item = ctx.task_item_repo.get_by_task(task_id)[0]
        assert ctx.video_parser.parse_video.await_count == 1
        assert item.url == f"https://v.example.com/{VALID_ID}.mp4"
        assert item.fallback_url == f"https://v.example.com/{VALID_ID}-wm.mp4"
        metadata = ctx.metadata_repo.get_by_task_item(item.id)
        assert metadata is not None and metadata.title == "视频标题"

    def test_image_set_has_no_video_fallback(self, api_env) -> None:
        client, _, _ = api_env
        payload = self._payload(
            type="image_set",
            no_watermark_url=None,
            watermark_url="https://v.example.com/wm.mp4",
            image_urls=["https://p.example.com/1.jpg", "https://p.example.com/2.jpg"],
            item_video_urls=["https://v.example.com/live.mp4", ""],
            item_types=["video", "image"],
        )
        task_id = client.post("/api/download/start", json=payload).json()["task_id"]
        item = ctx.task_item_repo.get_by_task(task_id)[0]
        assert item.fallback_url == ""
        assert item.url == "https://v.example.com/live.mp4\nhttps://p.example.com/2.jpg"


class TestMetadataExport:
    @pytest.fixture(autouse=True)
    def _enable_export(self, monkeypatch) -> None:
        import backend.api.download as download_api

        monkeypatch.setattr(download_api, "ENABLE_METADATA_EXPORT", True)

    def _seed(self, memory_db) -> int:
        task_id = ctx.task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="u",
                status="completed",
                download_dir="C:/D",
            )
        )
        item_id = ctx.task_item_repo.create(
            TaskItem(
                id=None, task_id=task_id, aweme_id=VALID_ID, url="https://v/x.mp4", type="video"
            )
        )
        ctx.metadata_repo.create(
            Metadata(
                id=None,
                task_item_id=item_id,
                aweme_id=VALID_ID,
                title="标题",
                desc="描述",
                author="作者",
                author_uid="sec",
                publish_time="2024-01-01T00:00:00Z",
                like_count=1,
                comment_count=2,
                share_count=3,
                collect_count=4,
                tags='["a","b"]',
                raw_json="{}",
            )
        )
        return task_id

    def test_export_json_and_csv(self, api_env) -> None:
        client, memory_db, _ = api_env
        task_id = self._seed(memory_db)
        json_resp = client.get(f"/api/download/export?format=json&task_id={task_id}")
        assert json_resp.status_code == 200
        rows = json_resp.json()
        assert rows[0]["aweme_id"] == VALID_ID
        assert rows[0]["tags"] == ["a", "b"]
        assert "attachment" in json_resp.headers["content-disposition"]

        csv_resp = client.get("/api/download/export?format=csv")
        assert csv_resp.status_code == 200
        assert csv_resp.text.startswith("\ufefftask_item_id,aweme_id,title")
        assert "a;b" in csv_resp.text

    def test_export_disabled_by_default(self, api_env, monkeypatch) -> None:
        import backend.api.download as download_api

        client, _, _ = api_env
        monkeypatch.setattr(download_api, "ENABLE_METADATA_EXPORT", False)
        for fmt in ("json", "csv"):
            resp = client.get(f"/api/download/export?format={fmt}")
            assert resp.status_code == 403
            assert "已关闭" in resp.json()["detail"]

    def test_export_validation(self, api_env) -> None:
        client, _, _ = api_env
        assert client.get("/api/download/export?format=xml").status_code == 400
        assert client.get("/api/download/export?format=json&task_id=99999").status_code == 404
        ctx.metadata_repo = None
        assert client.get("/api/download/export?format=json").status_code == 503


class TestWorkDirCleanup:
    def test_delete_task_item_removes_work_dir(self, api_env) -> None:
        client, _, tmp_path = api_env
        task_id = ctx.task_repo.create(
            Task(
                id=None,
                source_type="single",
                source_url="u",
                status="completed",
                download_dir=str(tmp_path),
            )
        )
        work_dir = tmp_path / "作者 - 标题"
        work_dir.mkdir()
        video = work_dir / "作者 - 标题.mp4"
        video.write_bytes(b"v")
        (work_dir / "cover.jpg").write_bytes(b"c")
        item_id = ctx.task_item_repo.create(
            TaskItem(
                id=None,
                task_id=task_id,
                aweme_id=VALID_ID,
                url="https://v/x.mp4",
                type="video",
                status="completed",
                local_path=str(video),
                output_dir=str(work_dir),
            )
        )
        response = client.delete(f"/api/download/tasks/items/{item_id}")
        assert response.status_code == 200
        assert not work_dir.exists()

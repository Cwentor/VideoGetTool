"""抖音下载输出布局、元数据文件、重名序号与回退直链测试。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx

import downloader.downloader as downloader_module
from app.database import get_memory_connection
from app.models import Cookie, Metadata, Task, TaskItem
from app.repositories import (
    ConfigRepository,
    CookieRepository,
    MetadataRepository,
    TaskItemRepository,
    TaskRepository,
)
from crawlers.video_parser import VideoInfo
from downloader.downloader import Downloader
from downloader.progress_reporter import ProgressReporter


def _make_metadata(conn, task_item_id: int, raw: dict | None = None) -> Metadata:
    repo = MetadataRepository(conn)
    metadata = Metadata(
        id=None,
        task_item_id=task_item_id,
        aweme_id="7000000000000000001",
        title="作品标题",
        desc="作品描述文本",
        author="作者A",
        author_uid="sec_author",
        publish_time="2024-01-01T00:00:00Z",
        like_count=10,
        comment_count=2,
        share_count=1,
        collect_count=3,
        tags=json.dumps(["标签1", "标签2"], ensure_ascii=False),
        raw_json=json.dumps(
            raw or {"aweme_id": "7000000000000000001", "desc": "x"}, ensure_ascii=False
        ),
    )
    metadata.id = repo.create(metadata)
    return metadata


def _setup_item(
    tmp_path: Path,
    *,
    title: str = "作品标题",
    author: str = "作者A",
    item_type: str = "video",
    url: str = "https://cdn.example.com/video.mp4",
    cover_url: str | None = "https://cdn.example.com/cover.jpg",
    fallback_url: str = "",
    item_types: str = "",
    metadata_format: str = "json",
    raw: dict | None = None,
    video_parser=None,
    cookie_repo=None,
    conn=None,
):
    if conn is None:
        conn = get_memory_connection()
    task_repo = TaskRepository(conn)
    item_repo = TaskItemRepository(conn)
    config_repo = ConfigRepository(conn)
    config_repo.set("metadata_format", metadata_format)
    task_id = task_repo.create(
        Task(
            id=None,
            source_type="single",
            source_url="https://www.douyin.com/video/7000000000000000001",
            status="pending",
            download_dir=str(tmp_path),
        )
    )
    item = TaskItem(
        id=None,
        task_id=task_id,
        aweme_id="7000000000000000001",
        url=url,
        title=title,
        author=author,
        author_sec_id="sec_author",
        type=item_type,
        cover_url=cover_url,
        item_types=item_types,
        fallback_url=fallback_url,
        status="pending",
    )
    item.id = item_repo.create(item)
    _make_metadata(conn, item.id, raw)
    reporter = MagicMock(spec=ProgressReporter)
    return conn, task_repo, item_repo, reporter, item, video_parser, cookie_repo


def _downloader(conn, reporter, handler, video_parser=None, cookie_repo=None) -> Downloader:
    http_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        headers={"Referer": "https://www.douyin.com/", "User-Agent": "test"},
    )
    return Downloader(
        reporter,
        http_client,
        asyncio.Semaphore(4),
        conn,
        video_parser=video_parser,
        cookie_repository=cookie_repo,
    )


def _handler(media: dict[str, bytes], cover: bytes = b"cover-bytes"):
    def handle(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "HEAD":
            content = media.get(url)
            if content is None:
                return httpx.Response(404)
            return httpx.Response(200, headers={"content-length": str(len(content))})
        if url.startswith("https://cdn.example.com/cover"):
            return httpx.Response(200, content=cover, headers={"content-type": "image/jpeg"})
        if url in media:
            return httpx.Response(200, content=media[url])
        return httpx.Response(403, content=b"forbidden")

    return handle


class TestVideoOutputLayout:
    async def test_video_download_writes_work_dir_and_aux_files(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setattr(downloader_module, "WRITE_AUXILIARY_FILES", True)
        monkeypatch.setattr(downloader_module, "DOWNLOAD_COVER", True)
        conn, _, item_repo, reporter, item, _, _ = _setup_item(tmp_path)
        handler = _handler({"https://cdn.example.com/video.mp4": b"video-bytes"})
        dl = _downloader(conn, reporter, handler)
        result = await dl.download(item)
        base = "作者A - 作品标题"
        work_dir = tmp_path / base
        assert result.success is True
        assert Path(result.local_path) == work_dir / f"{base}.mp4"
        assert Path(result.local_path).read_bytes() == b"video-bytes"
        assert (work_dir / "cover.jpg").read_bytes() == b"cover-bytes"
        assert (work_dir / "desc.txt").read_text(encoding="utf-8") == "作品描述文本"
        assert json.loads((work_dir / "raw.json").read_text(encoding="utf-8"))["desc"] == "x"
        metadata = json.loads((work_dir / "metadata.json").read_text(encoding="utf-8"))
        assert metadata["title"] == "作品标题"
        assert metadata["author"] == "作者A"
        assert metadata["tags"] == ["标签1", "标签2"]
        saved = item_repo.get(item.id)
        assert saved is not None and saved.status == "completed"
        assert saved.local_path == str((work_dir / f"{base}.mp4").resolve())
        assert saved.output_dir == str(work_dir)

    async def test_auxiliary_and_cover_disabled_by_default(self, tmp_path: Path) -> None:
        conn, _, item_repo, reporter, item, _, _ = _setup_item(tmp_path)
        handler = _handler({"https://cdn.example.com/video.mp4": b"video-bytes"})
        dl = _downloader(conn, reporter, handler)
        result = await dl.download(item)
        base = "作者A - 作品标题"
        work_dir = tmp_path / base
        assert result.success is True
        assert (work_dir / f"{base}.mp4").read_bytes() == b"video-bytes"
        assert not (work_dir / "cover.jpg").exists()
        assert not (work_dir / "desc.txt").exists()
        assert not (work_dir / "raw.json").exists()
        assert not (work_dir / "metadata.json").exists()
        assert not (work_dir / "metadata.csv").exists()

    async def test_duplicate_titles_get_numbered_work_dirs(self, tmp_path: Path) -> None:
        conn, _, item_repo, reporter, first, _, _ = _setup_item(tmp_path)
        handler = _handler({"https://cdn.example.com/video.mp4": b"video-bytes"})
        dl = _downloader(conn, reporter, handler)
        first_result = await dl.download(first)
        assert first_result.success

        second = TaskItem(
            id=None,
            task_id=first.task_id,
            aweme_id="7000000000000000002",
            url="https://cdn.example.com/video.mp4",
            title="作品标题",
            author="作者A",
            type="video",
            status="pending",
        )
        second.id = item_repo.create(second)
        second_result = await dl.download(second)
        assert second_result.success
        first_dir = tmp_path / "作者A - 作品标题"
        second_dir = tmp_path / "作者A - 作品标题 (2)"
        assert Path(first_result.local_path).parent == first_dir
        assert Path(second_result.local_path).parent == second_dir
        assert (first_dir / "作者A - 作品标题.mp4").exists()
        assert (second_dir / "作者A - 作品标题.mp4").exists()

    async def test_retry_reuses_same_output_dir(self, tmp_path: Path) -> None:
        conn, _, _, reporter, item, _, _ = _setup_item(tmp_path)
        handler = _handler({"https://cdn.example.com/video.mp4": b"video-bytes"})
        dl = _downloader(conn, reporter, handler)
        first = await dl.download(item)
        second = await dl.download(item)
        assert first.success and second.success
        assert Path(first.local_path) == Path(second.local_path)
        assert not (tmp_path / "作者A - 作品标题 (2)").exists()

    async def test_csv_metadata_format(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(downloader_module, "WRITE_AUXILIARY_FILES", True)
        conn, _, _, reporter, item, _, _ = _setup_item(tmp_path, metadata_format="csv")
        handler = _handler({"https://cdn.example.com/video.mp4": b"video-bytes"})
        dl = _downloader(conn, reporter, handler)
        result = await dl.download(item)
        assert result.success
        work_dir = Path(result.local_path).parent
        csv_text = (work_dir / "metadata.csv").read_text(encoding="utf-8-sig")
        assert "aweme_id,title" in csv_text
        assert "作品标题" in csv_text
        assert "标签1;标签2" in csv_text
        assert not (work_dir / "metadata.json").exists()


class TestImageSetOutput:
    async def test_image_set_writes_items_and_metadata(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(downloader_module, "WRITE_AUXILIARY_FILES", True)
        monkeypatch.setattr(downloader_module, "DOWNLOAD_COVER", True)
        urls = "https://cdn.example.com/p1.jpg\nhttps://cdn.example.com/clip.mp4"
        conn, _, item_repo, reporter, item, _, _ = _setup_item(
            tmp_path,
            item_type="image_set",
            url=urls,
            item_types=json.dumps(["image", "video"]),
        )
        media = {
            "https://cdn.example.com/p1.jpg": b"image-1",
            "https://cdn.example.com/clip.mp4": b"clip-video",
        }
        dl = _downloader(conn, reporter, _handler(media))
        result = await dl.download(item)
        base = "作者A - 作品标题"
        work_dir = tmp_path / base
        assert result.success
        assert Path(result.local_path) == work_dir
        assert (work_dir / f"{base}-1.jpg").read_bytes() == b"image-1"
        assert (work_dir / f"{base}-2.mp4").read_bytes() == b"clip-video"
        assert (work_dir / "cover.jpg").exists()
        assert (work_dir / "metadata.json").exists()
        saved = item_repo.get(item.id)
        assert saved is not None and saved.status == "completed"
        assert saved.output_dir == str(work_dir)


class TestFallbackAndReparse:
    async def test_watermark_fallback_on_403(self, tmp_path: Path) -> None:
        primary = "https://cdn.example.com/clean.mp4"
        fallback = "https://cdn.example.com/watermark.mp4"
        conn, _, item_repo, reporter, item, _, _ = _setup_item(
            tmp_path, url=primary, fallback_url=fallback, cover_url=None
        )
        handler = _handler({fallback: b"wm-bytes"})
        dl = _downloader(conn, reporter, handler)
        result = await dl.download(item)
        assert result.success
        assert Path(result.local_path).read_bytes() == b"wm-bytes"
        saved = item_repo.get(item.id)
        assert saved is not None
        assert saved.url == fallback
        assert saved.fallback_url == ""

    async def test_reparse_on_403_recovers_fresh_url(self, tmp_path: Path) -> None:
        old = "https://cdn.example.com/old.mp4"
        fresh = "https://cdn.example.com/fresh.mp4"
        conn = get_memory_connection()
        cookies = CookieRepository(conn)
        cookies.add(
            Cookie(id=None, content="UIFID_TEMP=u", status="valid", created_at="2026-01-01")
        )
        video_parser = AsyncMock()
        video_parser.parse_video.return_value = VideoInfo(
            aweme_id="7000000000000000001",
            type="video",
            title="t",
            author="a",
            author_sec_id="s",
            duration="1s",
            cover_url="",
            no_watermark_url=fresh,
            image_urls=[],
            publish_time=None,
            like_count=0,
            comment_count=0,
            share_count=0,
            collect_count=0,
            tags=[],
            raw_json={},
            watermark_url="https://cdn.example.com/wm.mp4",
        )
        conn, _, item_repo, reporter, item, _, _ = _setup_item(
            tmp_path,
            url=old,
            cover_url=None,
            video_parser=video_parser,
            cookie_repo=cookies,
            conn=conn,
        )
        dl = _downloader(
            conn,
            reporter,
            _handler({fresh: b"fresh-bytes"}),
            video_parser=video_parser,
            cookie_repo=cookies,
        )
        result = await dl.download(item)
        assert result.success
        assert Path(result.local_path).read_bytes() == b"fresh-bytes"
        saved = item_repo.get(item.id)
        assert saved is not None
        assert saved.url == fresh
        assert saved.fallback_url == "https://cdn.example.com/wm.mp4"

    async def test_all_urls_fail_marks_failed(self, tmp_path: Path) -> None:
        conn, _, item_repo, reporter, item, _, _ = _setup_item(
            tmp_path, cover_url=None, fallback_url="https://cdn.example.com/wm.mp4"
        )
        dl = _downloader(conn, reporter, _handler({}))
        result = await dl.download(item)
        assert result.success is False
        saved = item_repo.get(item.id)
        assert saved is not None and saved.status == "failed"

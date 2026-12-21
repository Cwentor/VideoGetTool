"""共享作品解析器、VideoParser 新字段与 MixCrawler 测试。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from crawlers.douyin.mix_crawler import MixCrawler
from crawlers.douyin.parser import parse_aweme_detail, parse_post_item
from crawlers.exceptions import InvalidAwemeIdError, MixNotFoundError, VideoNotFoundError
from crawlers.video_parser import VideoParser

VALID_ID = "7000000000000000001"
VALID_ID_2 = "7000000000000000002"


def _response(payload: dict, status_code: int = 200) -> httpx.Response:
    return httpx.Response(
        status_code=status_code,
        json=payload,
        request=httpx.Request("GET", "https://www.douyin.com/aweme/v1/web/aweme/detail/"),
    )


def _detail(**overrides) -> dict:
    detail = {
        "aweme_id": VALID_ID,
        "desc": "测试视频 #标签",
        "create_time": 1700000000,
        "author": {"nickname": "作者", "sec_uid": "sec_auth_001"},
        "video": {
            "duration": 15000,
            "play_addr": {"url_list": ["http://v3.example.com/play/clean.mp4"]},
            "download_addr": {"url_list": ["https://v3.example.com/download/wm.mp4"]},
            "cover": {"url_list": ["http://p3.example.com/cover.jpg"]},
        },
        "statistics": {
            "digg_count": 10,
            "comment_count": 2,
            "share_count": 1,
            "collect_count": 3,
        },
        "text_extra": [{"hashtag_name": "标签"}, {"hashtag_name": "标签"}, {}],
    }
    detail.update(overrides)
    return detail


class TestSharedParser:
    def test_normal_video_clean_and_watermark(self) -> None:
        info = parse_aweme_detail(_detail())
        assert info.type == "video"
        assert info.no_watermark_url == "https://v3.example.com/play/clean.mp4"
        assert info.watermark_url == "https://v3.example.com/download/wm.mp4"
        assert info.primary_url == info.no_watermark_url
        assert info.cover_url == "https://p3.example.com/cover.jpg"
        assert info.duration == "15s"
        assert info.tags == ["标签"]
        assert info.web_url == f"https://www.douyin.com/video/{VALID_ID}"

    def test_playwm_replacement_and_raw_watermark_fallback(self) -> None:
        detail = _detail()
        detail["video"] = {
            "duration": 61000,
            "play_addr": {"url_list": ["https://v.example.com/playwm/a.mp4"]},
        }
        info = parse_aweme_detail(detail)
        assert info.no_watermark_url == "https://v.example.com/play/a.mp4"
        assert info.watermark_url == "https://v.example.com/playwm/a.mp4"
        assert info.duration == "1:01"

    def test_watermark_only_falls_back_to_primary(self) -> None:
        detail = _detail()
        detail["video"] = {
            "duration": 20000,
            "download_addr": {"url_list": ["https://v.example.com/download/wm.mp4"]},
        }
        info = parse_aweme_detail(detail)
        assert info.no_watermark_url is None
        assert info.watermark_url == "https://v.example.com/download/wm.mp4"
        assert info.primary_url == info.watermark_url

    def test_image_set_ignores_music_play_addr_and_reads_live_photo(self) -> None:
        detail = _detail(
            images=[
                {
                    "url_list": ["https://p.example.com/img1.webp"],
                    "live_photo_type": 1,
                    "video": {"play_addr": {"url_list": ["https://v.example.com/clip.mp4"]}},
                },
                {"url_list": ["https://p.example.com/img2.jpg"], "clip_type": 4},
                {"url_list": ["https://p.example.com/img3.jpg"]},
                {"url_list": []},
            ]
        )
        detail["video"] = {
            "duration": 15000,
            "play_addr": {"url_list": ["https://music.example.com/bgm.mp3"]},
        }
        info = parse_aweme_detail(detail)
        assert info.type == "image_set"
        assert info.no_watermark_url is None
        assert info.watermark_url is None
        assert info.image_urls == [
            "https://p.example.com/img1.webp",
            "https://p.example.com/img2.jpg",
            "https://p.example.com/img3.jpg",
        ]
        assert info.item_video_urls == ["https://v.example.com/clip.mp4", "", ""]
        assert info.item_types == ["video", "video", "image"]
        assert info.merged_item_urls[0] == "https://v.example.com/clip.mp4"
        assert info.merged_item_urls[2] == "https://p.example.com/img3.jpg"
        assert info.web_url == f"https://www.douyin.com/note/{VALID_ID}"
        assert info.duration is None

    def test_long_video_threshold(self) -> None:
        detail = _detail()
        detail["video"]["duration"] = 1_800_000
        assert parse_aweme_detail(detail).type == "long_video"
        detail["video"]["duration"] = 1_799_999
        assert parse_aweme_detail(detail).type == "video"

    def test_cover_falls_back_to_first_image(self) -> None:
        detail = _detail(images=[{"url_list": ["https://p.example.com/only.jpg"]}])
        detail["video"] = {"duration": 0}
        info = parse_aweme_detail(detail)
        assert info.cover_url == "https://p.example.com/only.jpg"

    def test_post_item_maps_fields(self) -> None:
        post = parse_post_item(_detail())
        assert post.aweme_id == VALID_ID
        assert post.type == "video"
        assert post.create_time == "2023-11-14T22:13:20Z"
        assert post.image_count is None


class TestVideoParserNewBehavior:
    @pytest.fixture
    def client(self) -> MagicMock:
        client = MagicMock()
        client.get = AsyncMock()
        return client

    async def test_parse_video_returns_watermark_fallback(self, client: MagicMock) -> None:
        client.get.return_value = _response({"status_code": 0, "aweme_detail": _detail()})
        parser = VideoParser(client, MagicMock())
        info = await parser.parse_video(VALID_ID, "ttwid=fake")
        assert info.watermark_url == "https://v3.example.com/download/wm.mp4"
        assert info.raw_json["aweme_id"] == VALID_ID
        params = client.get.await_args.kwargs["params"]
        assert params["version_code"] == "290100"
        assert params["browser_version"] == "130.0.0.0"
        assert params["aweme_id"] == VALID_ID

    async def test_invalid_id_rejected_before_request(self, client: MagicMock) -> None:
        parser = VideoParser(client, MagicMock())
        with pytest.raises(InvalidAwemeIdError):
            await parser.parse_video("123", "cookie")
        client.get.assert_not_awaited()

    async def test_non_dict_payload_raises(self, client: MagicMock) -> None:
        client.get.return_value = _response(["not", "dict"])
        parser = VideoParser(client, MagicMock())
        with pytest.raises(VideoNotFoundError, match="结构异常"):
            await parser.parse_video(VALID_ID, "cookie")


class TestMixCrawler:
    @pytest.fixture
    def client(self) -> MagicMock:
        client = MagicMock()
        client.get = AsyncMock()
        return client

    @pytest.fixture
    def crawler(self, client: MagicMock) -> MixCrawler:
        return MixCrawler(client, MagicMock())

    async def test_paginates_all_items(self, crawler: MixCrawler, client: MagicMock) -> None:
        page1 = {
            "status_code": 0,
            "has_more": 1,
            "cursor": 100,
            "aweme_list": [_detail()],
        }
        second = _detail(aweme_id=VALID_ID_2)
        page2 = {"status_code": 0, "has_more": 0, "cursor": 0, "aweme_list": [second]}
        client.get.side_effect = [_response(page1), _response(page2)]
        with patch("crawlers.http_client.pagination_throttle", new=AsyncMock()) as throttle:
            items = [item async for item in crawler.fetch_mix_items("7000000000000000003", "c")]
        assert [item.aweme_id for item in items] == [VALID_ID, VALID_ID_2]
        first_params = client.get.await_args_list[0].kwargs["params"]
        second_params = client.get.await_args_list[1].kwargs["params"]
        assert first_params["mix_id"] == "7000000000000000003"
        assert first_params["cursor"] == "0"
        assert second_params["cursor"] == "100"
        throttle.assert_awaited_once()

    async def test_nonzero_status_raises(self, crawler: MixCrawler, client: MagicMock) -> None:
        client.get.return_value = _response({"status_code": 8, "status_msg": "不可见"})
        with pytest.raises(MixNotFoundError, match="不可见"):
            [item async for item in crawler.fetch_mix_items("7000000000000000003", "c")]

    async def test_non_json_raises(self, crawler: MixCrawler, client: MagicMock) -> None:
        bad = MagicMock()
        bad.json.side_effect = ValueError("bad json")
        client.get.return_value = bad
        with pytest.raises(MixNotFoundError, match="非 JSON"):
            [item async for item in crawler.fetch_mix_items("7000000000000000003", "c")]

    async def test_non_dict_payload_raises(self, crawler: MixCrawler, client: MagicMock) -> None:
        client.get.return_value = _response(["bad"])
        with pytest.raises(MixNotFoundError, match="结构异常"):
            [item async for item in crawler.fetch_mix_items("7000000000000000003", "c")]

    async def test_invalid_or_stalled_cursor_stops(
        self, crawler: MixCrawler, client: MagicMock
    ) -> None:
        client.get.side_effect = [
            _response({"status_code": 0, "has_more": 1, "cursor": "bad", "aweme_list": []}),
            _response({"status_code": 0, "has_more": 0, "cursor": 0, "aweme_list": []}),
        ]
        first = [item async for item in crawler.fetch_mix_items("7000000000000000003", "c")]
        second = [item async for item in crawler.fetch_mix_items("7000000000000000003", "c")]
        assert first == [] and second == []
        assert client.get.await_count == 2

    async def test_unchanged_cursor_stops(self, crawler: MixCrawler, client: MagicMock) -> None:
        client.get.return_value = _response(
            {"status_code": 0, "has_more": 1, "cursor": 0, "aweme_list": []}
        )
        assert [item async for item in crawler.fetch_mix_items("7000000000000000003", "c")] == []
        assert client.get.await_count == 1

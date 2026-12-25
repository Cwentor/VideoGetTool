"""主页作品抓取增强测试：多页翻页突破 30 上限、日期筛选与边界、倒序、去重与兼容性。

全部使用 mock HttpClient / 内存 SQLite，不打真实网络。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import database
from app.models import Subscription, SubscriptionItem, SubscriptionItemStatus
from app.repositories import SubscriptionRepository
from backend.state import ctx
from crawlers import api_spec
from crawlers.url_parser import ParsedURL
from crawlers.user_home_crawler import (
    HomeFilters,
    PostItem,
    UserHomeCrawler,
    local_date_to_timestamp,
    normalize_date_range,
)


def _ts(y: int, m: int, d: int, hh: int = 12, mm: int = 0, ss: int = 0) -> int:
    """本地时区日期时间 → Unix 秒。"""
    return int(datetime(y, m, d, hh, mm, ss).timestamp())


def _iso(unix_ts: int) -> str:
    from datetime import UTC

    return datetime.fromtimestamp(unix_ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _aweme(aweme_id: str, create_time: int, *, is_top: int = 0) -> dict:
    return {
        "aweme_id": aweme_id,
        "desc": f"title-{aweme_id}",
        "author": {"nickname": "作者", "sec_uid": "sec-author"},
        "video": {"cover": {"url_list": ["https://c.jpg"]}, "duration": 15000},
        "create_time": create_time,
        "is_top": is_top,
    }


def _page(awemes: list[dict], has_more: int, cursor: int | None) -> httpx.Response:
    return httpx.Response(
        status_code=200,
        json={
            "status_code": 0,
            "aweme_list": awemes,
            "has_more": has_more,
            "max_cursor": cursor,
        },
        request=httpx.Request("GET", api_spec.AWEME_POST_URL),
    )


def _post(aweme_id: str, publish_ts: int) -> PostItem:
    return PostItem(
        aweme_id=aweme_id,
        title=f"t-{aweme_id}",
        author="作者",
        author_sec_id="sec-author",
        cover_url="https://c.jpg",
        type="video",
        create_time=_iso(publish_ts),
        duration="15s",
        image_count=None,
    )


@pytest.fixture
def crawler_env(monkeypatch) -> tuple[UserHomeCrawler, MagicMock]:
    async def _noop_throttle() -> None:
        return None

    monkeypatch.setattr("crawlers.http_client.pagination_throttle", _noop_throttle)
    http_client = MagicMock(name="HttpClient")
    http_client.get = AsyncMock(name="HttpClient.get")
    return UserHomeCrawler(http_client, MagicMock(name="Signer")), http_client


class TestMultiPageAndBoundaries:
    async def test_auto_paginates_beyond_30_when_max_count_zero(self, crawler_env) -> None:
        crawler, http_client = crawler_env
        responses = []
        for p in range(4):
            awemes = [
                _aweme(f"a-{p * 20 + i:03d}", _ts(2026, 12, 20, 23) - (p * 20 + i) * 60)
                for i in range(20)
            ]
            responses.append(_page(awemes, 1 if p < 3 else 0, (p + 1) * 100))
        http_client.get.side_effect = responses

        items = [
            item
            async for item in crawler.fetch_user_posts("sec1", HomeFilters(max_count=0), "cookie")
        ]

        assert len(items) == 80
        assert len({i.aweme_id for i in items}) == 80
        assert http_client.get.await_count == 4
        cursors = [call.kwargs["params"]["max_cursor"] for call in http_client.get.await_args_list]
        assert cursors == ["0", "100", "200", "300"]

    async def test_date_range_auto_paginates_and_stops_at_start_boundary(self, crawler_env) -> None:
        crawler, http_client = crawler_env
        start_ts = local_date_to_timestamp("2026-12-10", end_of_day=False)
        end_ts = local_date_to_timestamp("2026-12-20", end_of_day=True)

        page1 = _page(
            [
                _aweme("too-new", _ts(2026, 12, 21, 9)),
                _aweme("in-20", _ts(2026, 12, 20, 18)),
                _aweme("in-15", _ts(2026, 12, 15, 10)),
            ],
            has_more=1,
            cursor=100,
        )
        # 部分命中、部分越过下界：本页处理后仍需确认下一页（下页非置顶全部越界即停）
        page2 = _page(
            [
                _aweme("in-12", _ts(2026, 12, 12, 8)),
                _aweme("in-start-edge", int(start_ts)),
                _aweme("old-early", int(start_ts) - 1),
            ],
            has_more=1,
            cursor=200,
        )
        page3 = _page(
            [
                _aweme("old-1", _ts(2026, 12, 9, 23, 59, 59)),
                _aweme("old-2", _ts(2026, 12, 1, 12)),
            ],
            has_more=1,
            cursor=300,
        )
        page4 = _page([_aweme("never-fetched", _ts(2026, 12, 14))], 0, 400)
        http_client.get.side_effect = [page1, page2, page3, page4]

        items = [
            item
            async for item in crawler.fetch_user_posts(
                "sec1",
                HomeFilters(start_date="2026-12-10", end_date="2026-12-20"),
                "cookie",
            )
        ]

        ids = {i.aweme_id for i in items}
        assert ids == {"in-20", "in-15", "in-12", "in-start-edge"}
        assert http_client.get.await_count == 3
        for i in items:
            ts = (
                datetime.strptime(i.create_time, "%Y-%m-%dT%H:%M:%SZ")
                .replace(tzinfo=__import__("datetime").UTC)
                .timestamp()
            )
            assert start_ts <= ts <= end_ts

    async def test_single_date_filter_and_local_timezone_edges(self, crawler_env) -> None:
        crawler, http_client = crawler_env
        day_start = int(local_date_to_timestamp("2026-12-15", end_of_day=False))
        day_end = int(local_date_to_timestamp("2026-12-15", end_of_day=True))
        http_client.get.return_value = _page(
            [
                _aweme("at-start", day_start),
                _aweme("at-end", day_end),
                _aweme("before", day_start - 1),
                _aweme("after", day_end + 1),
            ],
            has_more=0,
            cursor=0,
        )
        items = await crawler.fetch_user_posts_list(
            "sec1", HomeFilters(date="2026-12-15"), "cookie"
        )
        assert {i.aweme_id for i in items} == {"at-start", "at-end"}

    async def test_pinned_old_item_does_not_trigger_early_stop(self, crawler_env) -> None:
        crawler, http_client = crawler_env
        page1 = _page(
            [
                _aweme("pinned-old", _ts(2024, 1, 1, 12), is_top=1),
                _aweme("new-1", _ts(2026, 12, 14, 10)),
            ],
            has_more=1,
            cursor=100,
        )
        page2 = _page([_aweme("new-2", _ts(2026, 12, 12, 9))], has_more=0, cursor=200)
        http_client.get.side_effect = [page1, page2]

        items = await crawler.fetch_user_posts_list(
            "sec1", HomeFilters(start_date="2026-12-10"), "cookie"
        )
        assert [i.aweme_id for i in items] == ["new-1", "new-2"]
        assert http_client.get.await_count == 2

    async def test_duplicates_deduplicated_and_max_count_counts_unique(self, crawler_env) -> None:
        crawler, http_client = crawler_env
        t = _ts(2026, 12, 20)
        page1 = _page(
            [
                _aweme("A", t - 10),
                _aweme("B", t - 20),
                _aweme("A", t - 10),
                _aweme("B", t - 20),
            ],
            has_more=1,
            cursor=100,
        )
        page2 = _page(
            [_aweme("B", t - 20), _aweme("C", t - 30), _aweme("D", t - 40)],
            has_more=1,
            cursor=200,
        )
        page3 = _page([_aweme("E", t - 50)], has_more=0, cursor=300)
        http_client.get.side_effect = [page1, page2, page3]

        items = [
            item
            async for item in crawler.fetch_user_posts("sec1", HomeFilters(max_count=3), "cookie")
        ]
        assert [i.aweme_id for i in items] == ["A", "B", "C"]
        assert http_client.get.await_count == 2

        http_client.get.reset_mock()
        http_client.get.side_effect = [page1, page2, page3]
        all_items = await crawler.fetch_user_posts_list("sec1", HomeFilters(max_count=0), "cookie")
        assert sorted(i.aweme_id for i in all_items) == ["A", "B", "C", "D", "E"]

    async def test_fetch_user_posts_list_sorts_publish_time_desc_across_pages(
        self, crawler_env
    ) -> None:
        crawler, http_client = crawler_env
        base = _ts(2026, 12, 20)
        page1 = _page(
            [_aweme("p3", base - 300), _aweme("p5", base - 100), _aweme("p4", base - 200)],
            has_more=1,
            cursor=100,
        )
        page2 = _page(
            [_aweme("p2", base - 400), _aweme("p6", base), _aweme("p1", base - 500)],
            has_more=0,
            cursor=200,
        )
        http_client.get.side_effect = [page1, page2]
        items = await crawler.fetch_user_posts_list("sec1", HomeFilters(), "cookie")
        assert [i.aweme_id for i in items] == ["p6", "p5", "p4", "p3", "p2", "p1"]
        times = [i.create_time for i in items]
        assert times == sorted(times, reverse=True)

    async def test_cursor_cycle_and_invalid_cursors_terminate(self, crawler_env) -> None:
        crawler, http_client = crawler_env
        t = _ts(2026, 12, 20)
        p1 = _page([_aweme("1", t)], has_more=1, cursor=100)
        p2 = _page([_aweme("2", t - 60)], has_more=1, cursor=200)
        p3 = _page([_aweme("3", t - 120)], has_more=1, cursor=100)  # 循环回 100
        http_client.get.side_effect = [p1, p2, p3]
        items = [
            item
            async for item in crawler.fetch_user_posts("sec1", HomeFilters(max_count=0), "cookie")
        ]
        assert len(items) == 3
        assert http_client.get.await_count == 3

        http_client.get.reset_mock()
        http_client.get.side_effect = None
        http_client.get.return_value = _page([_aweme("x", t)], has_more=1, cursor=-5)
        neg = [item async for item in crawler.fetch_user_posts("sec1", HomeFilters(), "cookie")]
        assert len(neg) == 1
        assert http_client.get.await_count == 1

    async def test_empty_home_and_empty_filtered_results(self, crawler_env) -> None:
        crawler, http_client = crawler_env
        http_client.get.return_value = _page([], has_more=0, cursor=0)
        items = [
            item
            async for item in crawler.fetch_user_posts("sec1", HomeFilters(max_count=0), "cookie")
        ]
        assert items == []

        # 所有作品都晚于 end_date → 翻完所有页返回空列表，不报错
        http_client.get.side_effect = [
            _page([_aweme("new1", _ts(2026, 12, 25))], has_more=1, cursor=50),
            _page([_aweme("new2", _ts(2026, 12, 24))], has_more=0, cursor=0),
        ]
        empty = await crawler.fetch_user_posts_list(
            "sec1", HomeFilters(end_date="2026-12-01"), "cookie"
        )
        assert empty == []
        assert http_client.get.await_count == 3

    def test_normalize_date_range_validation(self) -> None:
        assert normalize_date_range(date="2026-12-15") == ("2026-12-15", "2026-12-15")
        assert normalize_date_range("", "", None) == (None, None)
        with pytest.raises(ValueError):
            normalize_date_range("2026-12-20", "2026-12-10")
        with pytest.raises(ValueError):
            normalize_date_range("2026-02-30", None)
        with pytest.raises(ValueError):
            normalize_date_range("2026-1-5", None)


# ==================== REST API 测试 ====================


@pytest.fixture
def crawler_api_client() -> TestClient:
    from backend.api.crawler import router

    fields = ("url_parser", "user_home_crawler", "cookie_repo")
    previous = {f: getattr(ctx, f) for f in fields}
    url_parser = MagicMock(name="URLParser")
    url_parser.parse = AsyncMock(
        return_value=ParsedURL(
            type="user_home",
            aweme_id=None,
            url="https://www.douyin.com/user/sec1",
            sec_user_id="sec1",
            original_text="https://www.douyin.com/user/sec1",
        )
    )
    ctx.url_parser = url_parser
    ctx.user_home_crawler = MagicMock(name="UserHomeCrawler")
    ctx.cookie_repo = None
    app = FastAPI()
    app.include_router(router, prefix="/api/crawler")
    try:
        yield TestClient(app)
    finally:
        for f, v in previous.items():
            setattr(ctx, f, v)


class TestFetchHomeApi:
    def test_unlimited_date_filter_returns_sorted_unique_items(self, crawler_api_client) -> None:
        base = _ts(2026, 12, 15, 23, 0)
        posts = [_post(f"a-{i:02d}", base - i * 60) for i in range(45)]
        # 故意乱序 + 重复 2 条
        stream = [posts[10], posts[0], *posts[1:], posts[0], posts[10]]

        async def iter_posts(*args, **kwargs):
            for p in stream:
                yield p

        ctx.user_home_crawler.fetch_user_posts = MagicMock(side_effect=iter_posts)
        resp = crawler_api_client.post(
            "/api/crawler/fetch-home",
            json={
                "url": "https://www.douyin.com/user/sec1",
                "max_items": 0,
                "start_date": "2026-12-15",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 45
        assert data["has_more"] is False
        times = [it["publish_time"] for it in data["items"]]
        assert times == sorted(times, reverse=True)
        filters = ctx.user_home_crawler.fetch_user_posts.call_args.args[1]
        assert filters.max_count == 0
        assert filters.start_date == "2026-12-15"

    def test_fetch_home_single_date_and_sort_flag(self, crawler_api_client) -> None:
        base = _ts(2026, 12, 15, 12)
        posts = [_post("old", base - 3600), _post("new", base + 3600)]

        async def iter_posts(*args, **kwargs):
            for p in posts:
                yield p

        ctx.user_home_crawler.fetch_user_posts = MagicMock(side_effect=iter_posts)
        resp = crawler_api_client.post(
            "/api/crawler/fetch-home",
            json={
                "url": "https://www.douyin.com/user/sec1",
                "max_items": 0,
                "date": "2026-12-15",
                "sort_by_publish_time": True,
            },
        )
        assert resp.status_code == 200
        assert [it["aweme_id"] for it in resp.json()["items"]] == ["new", "old"]
        filters = ctx.user_home_crawler.fetch_user_posts.call_args.args[1]
        assert filters.effective_start_date == "2026-12-15"
        assert filters.effective_end_date == "2026-12-15"

    def test_fetch_home_rejects_invalid_date_and_max_items(self, crawler_api_client) -> None:
        url = "https://www.douyin.com/user/sec1"
        assert (
            crawler_api_client.post(
                "/api/crawler/fetch-home",
                json={"url": url, "start_date": "2026-02-30"},
            ).status_code
            == 400
        )
        assert (
            crawler_api_client.post(
                "/api/crawler/fetch-home",
                json={"url": url, "start_date": "2026-12-20", "end_date": "2026-12-10"},
            ).status_code
            == 400
        )
        assert (
            crawler_api_client.post(
                "/api/crawler/fetch-home",
                json={"url": url, "max_items": -1},
            ).status_code
            == 400
        )


@pytest.fixture
def sub_api_client(memory_db) -> TestClient:
    from backend.api.subscription import router

    fields = ("subscription_repo", "url_parser", "subscription_scanner")
    previous = {f: getattr(ctx, f) for f in fields}
    ctx.subscription_repo = SubscriptionRepository(memory_db)
    ctx.url_parser = MagicMock(
        name="URLParser",
        parse=AsyncMock(
            return_value=ParsedURL(
                type="user_home",
                aweme_id=None,
                url="https://www.douyin.com/user/sec1",
                sec_user_id="sec1",
                original_text="https://www.douyin.com/user/sec1",
            )
        ),
    )
    ctx.subscription_scanner = None
    app = FastAPI()
    app.include_router(router, prefix="/api/subscription")
    try:
        yield TestClient(app)
    finally:
        for f, v in previous.items():
            setattr(ctx, f, v)


class TestSubscriptionApiDateAndLimit:
    def test_add_with_dates_and_unlimited_max_items(self, sub_api_client) -> None:
        resp = sub_api_client.post(
            "/api/subscription/add",
            json={
                "url": "https://www.douyin.com/user/sec1",
                "max_items": 0,
                "start_date": "2026-12-01",
                "end_date": "2026-12-20",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["max_items"] == 0
        assert data["start_date"] == "2026-12-01"
        assert data["end_date"] == "2026-12-20"

        bad_range = sub_api_client.post(
            "/api/subscription/add",
            json={
                "url": "https://www.douyin.com/user/sec1",
                "start_date": "2026-12-21",
                "end_date": "2026-12-20",
            },
        )
        assert bad_range.status_code == 400
        assert (
            sub_api_client.post(
                "/api/subscription/add",
                json={"url": "https://www.douyin.com/user/sec1", "max_items": 99999},
            ).status_code
            == 400
        )

    def test_update_and_clear_date_filters(self, sub_api_client) -> None:
        sub_id = sub_api_client.post(
            "/api/subscription/add",
            json={"url": "https://www.douyin.com/user/sec1", "start_date": "2026-12-01"},
        ).json()["id"]

        r = sub_api_client.post(
            f"/api/subscription/{sub_id}/update",
            json={"start_date": "2026-12-25", "end_date": "2026-12-10"},
        )
        assert r.status_code == 400
        # 校验失败不落库
        still = sub_api_client.get("/api/subscription/list").json()[0]
        assert still["start_date"] == "2026-12-01"

        ok = sub_api_client.post(
            f"/api/subscription/{sub_id}/update",
            json={"start_date": "2026-12-05", "max_items": 500},
        ).json()
        assert ok["start_date"] == "2026-12-05"
        assert ok["max_items"] == 500

        cleared = sub_api_client.post(
            f"/api/subscription/{sub_id}/update",
            json={"start_date": None, "max_items": 0},
        ).json()
        assert cleared["start_date"] is None
        assert cleared["max_items"] == 0

    def test_items_list_over_200_sorted_by_publish_time_and_date_filtered(
        self, sub_api_client, memory_db
    ) -> None:
        sub_id = sub_api_client.post(
            "/api/subscription/add", json={"url": "https://www.douyin.com/user/sec1"}
        ).json()["id"]
        repo: SubscriptionRepository = ctx.subscription_repo
        base = _ts(2026, 12, 20, 12)
        # 插入顺序与发布时间顺序相反，且超过旧的 200 条截断
        for i in range(230):
            ts = base - i * 3600  # 最新 i=0，最早 i=229
            repo.add_item(
                SubscriptionItem(
                    id=None,
                    subscription_id=sub_id,
                    aweme_id=f"w-{i:03d}",
                    url=f"https://www.douyin.com/video/w-{i:03d}",
                    title=f"item {i}",
                    type="video",
                    publish_time=_iso(ts),
                    status=SubscriptionItemStatus.NEW.value,
                )
            )

        all_items = sub_api_client.get(f"/api/subscription/{sub_id}/items?status=new").json()
        assert len(all_items) == 230
        times = [it["publish_time"] for it in all_items]
        assert times == sorted(times, reverse=True)
        assert all_items[0]["aweme_id"] == "w-000"

        # 过滤本地发布日期：2026-12-20 当天的作品
        filtered = sub_api_client.get(
            f"/api/subscription/{sub_id}/items",
            params={"status": "new", "start_date": "2026-12-20", "end_date": "2026-12-20"},
        ).json()
        assert len(filtered) > 0
        assert all("T12:" in it["publish_time"] or "T" in it["publish_time"] for it in filtered)
        assert all(
            datetime.fromisoformat(it["publish_time"].replace("Z", "+00:00"))
            .astimezone()
            .strftime("%Y-%m-%d")
            == "2026-12-20"
            for it in filtered
        )
        limited = sub_api_client.get(
            f"/api/subscription/{sub_id}/items", params={"limit": 5}
        ).json()
        assert len(limited) == 5


# ==================== DB 迁移与扫描器测试 ====================


def test_migration_v6_to_v7_adds_date_columns_and_lifts_legacy_30() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("""
            CREATE TABLE subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL,
                sec_user_id TEXT NOT NULL,
                name TEXT DEFAULT '',
                interval_minutes INTEGER DEFAULT 30,
                enabled INTEGER DEFAULT 1,
                max_items INTEGER DEFAULT 30,
                last_scan_at TEXT,
                last_scan_status TEXT DEFAULT '',
                last_scan_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """)
        for uid, mi in (("sec-a", 30), ("sec-b", 50)):
            conn.execute(
                "INSERT INTO subscriptions (url, sec_user_id, max_items, created_at, updated_at) "
                "VALUES (?, ?, ?, '2026-12-25', '2026-12-25')",
                (f"https://www.douyin.com/user/{uid}", uid, mi),
            )
        conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT)")
        conn.execute("INSERT INTO schema_version VALUES (6, '2026-12-25')")
        conn.commit()

        database.init_db(conn)
        database.migrate(conn)
        database.migrate(conn)  # 幂等

        repo = SubscriptionRepository(conn)
        rows = {s.sec_user_id: s for s in repo.get_all()}
        assert rows["sec-a"].max_items == 0
        assert rows["sec-b"].max_items == 50
        assert rows["sec-a"].start_date is None
        assert rows["sec-a"].end_date is None
        max_v = conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()["v"]
        assert max_v == database.SCHEMA_VERSION
    finally:
        conn.close()


class TestSubscriptionScannerPagination:
    @pytest.mark.asyncio
    async def test_scanner_passes_dates_and_unlimited_and_dedups(self, memory_db) -> None:
        from backend.services.subscription_scanner import SubscriptionScanner

        repo = SubscriptionRepository(memory_db)
        sub_id = repo.create(
            Subscription(
                id=None,
                url="https://www.douyin.com/user/sec1",
                sec_user_id="sec1",
                max_items=0,
                start_date="2026-12-01",
                end_date="2026-12-31",
            )
        )
        base = _ts(2026, 12, 20)
        captured_filters = []

        async def fake_fetch(sec, filters, cookie):
            captured_filters.append(filters)
            # 乱序 + 重复
            yield _post("b", base - 100)
            yield _post("a", base)
            yield _post("b", base - 100)

        crawler = MagicMock()
        crawler.fetch_user_posts = MagicMock(side_effect=fake_fetch)
        url_parser = MagicMock()
        url_parser.parse = AsyncMock(
            return_value=ParsedURL(
                type="user_home",
                aweme_id=None,
                url="https://www.douyin.com/user/sec1",
                sec_user_id="sec1",
                original_text="https://www.douyin.com/user/sec1",
            )
        )
        scanner = SubscriptionScanner(
            subscription_repo=repo,
            url_parser=url_parser,
            user_home_crawler=crawler,
            cookie_repo=MagicMock(get_valid=MagicMock(return_value=None)),
        )
        result = await scanner.scan_subscription(sub_id)
        assert result.status == "ok"
        assert result.new_count == 2
        assert captured_filters[0].max_count == 0
        assert captured_filters[0].start_date == "2026-12-01"
        assert captured_filters[0].end_date == "2026-12-31"
        items = repo.get_items(sub_id)
        assert [i.aweme_id for i in items] == ["a", "b"]  # 按发布时间倒序

    @pytest.mark.asyncio
    async def test_incremental_scan_stops_after_consecutive_known_but_date_scan_continues(
        self, memory_db
    ) -> None:
        from backend.services.subscription_scanner import SubscriptionScanner

        repo = SubscriptionRepository(memory_db)
        sub_id = repo.create(
            Subscription(
                id=None,
                url="https://www.douyin.com/user/sec1",
                sec_user_id="sec1",
                max_items=0,
            )
        )
        base = _ts(2026, 12, 20)
        for i in range(25):
            repo.add_item(
                SubscriptionItem(
                    id=None,
                    subscription_id=sub_id,
                    aweme_id=f"known-{i}",
                    url=f"https://www.douyin.com/video/known-{i}",
                    type="video",
                    publish_time=_iso(base - i * 60),
                    status=SubscriptionItemStatus.ACCEPTED.value,
                )
            )

        async def fake_fetch(*args, **kwargs):
            for i in range(25):
                yield _post(f"known-{i}", base - i * 60)
            yield _post("behind-known-wall", base - 5000)

        crawler = MagicMock()
        crawler.fetch_user_posts = MagicMock(side_effect=fake_fetch)
        url_parser = MagicMock()
        url_parser.parse = AsyncMock(
            return_value=ParsedURL(
                type="user_home",
                aweme_id=None,
                url="https://www.douyin.com/user/sec1",
                sec_user_id="sec1",
                original_text="https://www.douyin.com/user/sec1",
            )
        )
        scanner = SubscriptionScanner(
            subscription_repo=repo,
            url_parser=url_parser,
            user_home_crawler=crawler,
            cookie_repo=None,
        )

        r1 = await scanner.scan_subscription(sub_id)
        assert r1.status == "ok"
        assert r1.new_count == 0
        assert r1.scanned_items == 20  # 连续 20 条已入库即提前收尾
        assert repo.get_item_by_aweme_id(sub_id, "behind-known-wall") is None

        # 显式设置日期下界时不因已入库作品墙提前终止（用于历史回溯补齐）
        repo.update(sub_id, start_date="2026-12-01")
        r2 = await scanner.scan_subscription(sub_id)
        assert r2.status == "ok"
        assert r2.new_count == 1
        assert repo.get_item_by_aweme_id(sub_id, "behind-known-wall") is not None

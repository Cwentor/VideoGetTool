"""抖音请求健康、熔断限速、浏览器回退与 HttpClient 行为测试。"""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock

import httpx
import pytest

from app.models import Cookie
from crawlers.douyin.resilience import (
    AsyncTokenBucket,
    CircuitBreaker,
    IdentityHealthTracker,
    RequestPolicy,
)
from crawlers.exceptions import (
    CircuitOpenError,
    NetworkError,
    SignatureRejectedError,
)
from crawlers.http_client import HttpClient
from crawlers.signer.browser_fallback import (
    _capture_signed_request,
    _cookie_params,
    _extract_signature_headers,
    find_browser_executable,
)
from crawlers.signer.models import SignedRequest

pytestmark = pytest.mark.signer

_URL = "https://www.douyin.com/aweme/v1/web/aweme/detail/"


def _policy(**overrides) -> RequestPolicy:
    defaults = {
        "bucket_capacity": 100.0,
        "bucket_refill_per_second": 100.0,
        "breaker_failure_threshold": 5,
        "breaker_cooldown_seconds": 30.0,
    }
    defaults.update(overrides)
    return RequestPolicy(**defaults)


class _FakeSigner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, str | None]] = []

    def sign(self, url, params, user_agent=None, cookie=None) -> SignedRequest:
        from urllib.parse import urlencode

        self.calls.append((url, dict(params), cookie))
        query = urlencode({**params, "msToken": "m", "a_bogus": "native-" + "A" * 44})
        return SignedRequest(query=query, params={"a_bogus": "native"}, headers={})


class _FakeBrowserSigner:
    def __init__(self) -> None:
        self.calls = 0

    async def sign(self, url, params, cookie) -> SignedRequest:
        self.calls += 1
        return SignedRequest(
            query="browser=1&a_bogus=browser-sig",
            params={"a_bogus": "browser-sig"},
            headers={
                "uifid": "browser-uifid",
                "x-secsdk-web-signature": "sig",
                "x-secsdk-web-expire": "123",
            },
            signer="browser",
            algorithm="browser",
        )


def _cookie_repo():
    from app.database import get_memory_connection
    from app.repositories import CookieRepository

    conn = get_memory_connection()
    repo = CookieRepository(conn)
    repo.add(
        Cookie(
            id=None,
            content="ttwid=1; UIFID_TEMP=u1; s_v_web_id=verify_v1; msToken=mt1",
            label="A",
            status="valid",
            last_used="2026-01-01T00:00:00",
            created_at="2026-01-01T00:00:00",
        )
    )
    return repo


def _client(
    repo,
    signer=None,
    *,
    policy: RequestPolicy | None = None,
    browser=None,
) -> tuple[HttpClient, AsyncMock]:
    client = HttpClient(
        repo,
        signer or _FakeSigner(),
        policy=policy or _policy(),
        browser_signer=browser if browser is not None else _FakeBrowserSigner(),
        enable_browser_fallback=True,
    )
    transport = AsyncMock(name="AsyncSession")
    client._client = transport
    return client, transport


def _resp(status: int, **kwargs) -> httpx.Response:
    return httpx.Response(
        status_code=status,
        request=httpx.Request("GET", _URL),
        **kwargs,
    )


class TestResilienceComponents:
    def test_identity_health_grades(self) -> None:
        tracker = IdentityHealthTracker()
        assert tracker.grade("cookie:1") == "healthy"
        tracker.record_failure("cookie:1")
        assert tracker.score("cookie:1") == 75
        assert tracker.grade("cookie:1") == "degraded"
        tracker.record_failure("cookie:1")
        assert tracker.score("cookie:1") == 50
        tracker.record_failure("cookie:1")
        assert tracker.score("cookie:1") == 25
        assert tracker.grade("cookie:1") == "cooling"
        tracker.record_failure("cookie:1")
        assert tracker.grade("cookie:1") == "unhealthy"
        tracker.record_success("cookie:1")
        assert tracker.grade("cookie:1") == "unhealthy"
        snapshot = tracker.snapshot("cookie:1")
        assert snapshot["failures"] == 4 and snapshot["successes"] == 1

    def test_identity_health_soft_failure(self) -> None:
        tracker = IdentityHealthTracker()
        tracker.record_failure("cookie:1", severe=False)
        assert tracker.score("cookie:1") == 88

    async def test_token_bucket_waits_when_empty(self) -> None:
        now = [0.0]
        sleeps: list[float] = []

        def clock() -> float:
            return now[0]

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        bucket = AsyncTokenBucket(capacity=2, refill_per_second=1, clock=clock, sleep=fake_sleep)
        await bucket.acquire()
        await bucket.acquire()
        assert bucket.tokens < 1
        await bucket.acquire()
        assert sleeps and sleeps[0] > 0

    def test_circuit_breaker_lifecycle(self) -> None:
        now = [0.0]
        breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=10, clock=lambda: now[0])
        assert not breaker.is_open("/x/")
        breaker.record_failure("/x/")
        assert not breaker.is_open("/x/")
        breaker.record_failure("/x/")
        assert breaker.is_open("/x/")
        assert breaker.retry_after("/x/") == 10
        now[0] = 11
        assert not breaker.is_open("/x/")
        breaker.record_success("/x/")
        assert breaker.snapshot("/x/")["consecutive_failures"] == 0

    async def test_policy_combines_components(self) -> None:
        policy = _policy(breaker_failure_threshold=1)
        await policy.acquire("cookie:1", _URL)
        policy.record_failure("cookie:1", _URL)
        assert not policy.allow_endpoint(_URL)
        assert policy.identity_grade("cookie:1") == "degraded"

    async def test_policy_custom_bucket_factory(self) -> None:
        created = []

        def factory() -> AsyncTokenBucket:
            bucket = AsyncTokenBucket(capacity=1, refill_per_second=1)
            created.append(bucket)
            return bucket

        policy = _policy(bucket_factory=factory)
        await policy.acquire("anonymous", _URL)
        await policy.acquire("anonymous", _URL)
        assert len(created) == 1


class TestHttpClientResilience:
    async def test_signature_refusal_triggers_browser_fallback(self, caplog) -> None:
        repo = _cookie_repo()
        browser = _FakeBrowserSigner()
        signer = _FakeSigner()
        client, transport = _client(repo, signer, browser=browser)
        transport.get.side_effect = [
            _resp(403, text="Blocked by ArgusSecurityPlugin Uifid Not Found"),
            _resp(200, json={"status_code": 0, "aweme_detail": {"aweme_id": "1"}}),
        ]
        with caplog.at_level(logging.INFO, logger="crawlers.http_client"):
            response = await client.get(_URL, {"aweme_id": "7000000000000000001"})
        assert response.status_code == 200
        assert transport.get.await_count == 2
        assert browser.calls == 1
        second_args = transport.get.await_args_list[1]
        assert "browser=1" in second_args.args[0]
        headers = second_args.kwargs["headers"]
        assert headers["uifid"] == "browser-uifid"
        assert headers["x-secsdk-web-signature"] == "sig"
        cookie = repo.get_all()[0]
        assert cookie.fail_count == 0
        assert any("douyin.request" in record.message for record in caplog.records)

    async def test_signature_refusal_without_browser_raises(self) -> None:
        repo = _cookie_repo()
        client, transport = _client(repo, browser=None)
        client._browser_signer = None
        client._enable_browser_fallback = False
        transport.get.return_value = _resp(403, text="signature not found")
        with pytest.raises(SignatureRejectedError):
            await client.get(_URL, {"aweme_id": "7000000000000000001"})
        assert transport.get.await_count == 1

    async def test_browser_fallback_failure_keeps_original_error(self) -> None:
        class BrokenBrowser:
            async def sign(self, url, params, cookie):
                raise RuntimeError("browser crashed")

        repo = _cookie_repo()
        client, transport = _client(repo, browser=BrokenBrowser())
        transport.get.return_value = _resp(403, text="uifid not found")
        with pytest.raises(SignatureRejectedError):
            await client.get(_URL, {"aweme_id": "7000000000000000001"})

    async def test_empty_json_body_triggers_browser_fallback(self) -> None:
        repo = _cookie_repo()
        browser = _FakeBrowserSigner()
        client, transport = _client(repo, browser=browser)
        transport.get.side_effect = [
            _resp(200, content=b"", headers={"content-type": "application/json"}),
            _resp(200, json={"status_code": 0}),
        ]
        response = await client.get(_URL, {"aweme_id": "7000000000000000001"})
        assert response.status_code == 200
        assert browser.calls == 1

    async def test_circuit_breaker_opens_after_failures(self) -> None:
        repo = _cookie_repo()
        policy = _policy(breaker_failure_threshold=2)
        client, transport = _client(repo, policy=policy)
        transport.get.return_value = _resp(500, text="server error")
        with pytest.raises(NetworkError):
            await client.get(_URL, {"aweme_id": "1"})
        with pytest.raises(NetworkError):
            await client.get(_URL, {"aweme_id": "1"})
        with pytest.raises(CircuitOpenError):
            await client.get(_URL, {"aweme_id": "1"})
        assert transport.get.await_count == 2

    async def test_pool_prefers_healthier_cookie(self) -> None:
        from app.database import get_memory_connection
        from app.repositories import CookieRepository

        conn = get_memory_connection()
        repo = CookieRepository(conn)
        first_id = repo.add(
            Cookie(
                id=None,
                content="ttwid=a",
                status="valid",
                last_used="2026-01-01",
                created_at="2026-01-01",
            )
        )
        second_id = repo.add(
            Cookie(
                id=None,
                content="ttwid=b",
                status="valid",
                last_used="2026-01-02",
                created_at="2026-01-01",
            )
        )
        policy = _policy()
        client = HttpClient(repo, _FakeSigner(), policy=policy, enable_browser_fallback=False)
        assert client.get_cookie_from_pool().id == first_id
        policy.health.record_failure(f"cookie:{first_id}")
        assert client.get_cookie_from_pool().id == second_id

    async def test_auto_switch_resigns_with_next_cookie(self) -> None:
        from app.database import get_memory_connection
        from app.repositories import CookieRepository

        conn = get_memory_connection()
        repo = CookieRepository(conn)
        repo.add(
            Cookie(
                id=None,
                content="UIFID_TEMP=one",
                status="valid",
                last_used="2026-01-01",
                created_at="2026-01-01",
            )
        )
        repo.add(
            Cookie(
                id=None,
                content="UIFID_TEMP=two",
                status="valid",
                last_used="2026-01-02",
                created_at="2026-01-01",
            )
        )
        signer = _FakeSigner()
        client, transport = _client(repo, signer)
        transport.get.side_effect = [
            _resp(461, text="blocked", headers={"content-type": "text/html"}),
            _resp(200, json={"status_code": 0}),
        ]
        response = await client.get(_URL, {"aweme_id": "1"})
        assert response.status_code == 200
        assert [call[2] for call in signer.calls] == ["UIFID_TEMP=one", "UIFID_TEMP=two"]


class TestBrowserHelpers:
    def test_cookie_params_and_headers(self) -> None:
        cookies = _cookie_params("UIFID_TEMP=u1; s_v_web_id=v1; empty=")
        assert {"name": "UIFID_TEMP", "value": "u1", "url": "https://www.douyin.com/"} in cookies
        headers = _extract_signature_headers(
            {"UIFID": "u", "X-SECSDK-WEB-SIGNATURE": "s", "X-Secsdk-Web-Expire": "1", "Other": "x"}
        )
        assert headers == {
            "uifid": "u",
            "x-secsdk-web-signature": "s",
            "x-secsdk-web-expire": "1",
        }

    def test_capture_signed_request(self) -> None:
        events = [
            {"url": "https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id=1", "headers": {}},
            {
                "url": "https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id=1&a_bogus=abc&uifid=u1",
                "headers": {
                    "uifid": "u1",
                    "x-secsdk-web-signature": "sig",
                    "x-secsdk-web-expire": "9",
                },
            },
        ]
        captured = _capture_signed_request(_URL, events)
        assert captured is not None
        assert captured.signer == "browser"
        assert captured.params["a_bogus"] == "abc"
        assert captured.headers["uifid"] == "u1"
        assert _capture_signed_request(_URL, events[:1]) is None
        assert _capture_signed_request("https://www.douyin.com/other/", events) is None

    def test_find_browser_respects_env(self, tmp_path, monkeypatch) -> None:
        exe = tmp_path / "fake-browser.exe"
        exe.write_text("x")
        monkeypatch.setenv("VGT_BROWSER_PATH", str(exe))
        assert find_browser_executable() == str(exe)

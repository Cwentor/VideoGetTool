"""抖音 HTTP 客户端。

职责：
- 请求签名（业务参数 + A-Bogus + 访客/网页签名，按完整查询串发送）
- Cookie 池选择（结合身份健康分级）与失败上报/自动切换
- 风控响应分类（461/412/429/验证页/签名拒绝/空响应）
- 限流重试、端点熔断、token bucket、结构化请求日志
- 签名被拒绝时触发一次无头浏览器回退
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from curl_cffi.requests import AsyncSession
from curl_cffi.requests import Response as CurlResponse
from curl_cffi.requests.exceptions import RequestException as CurlRequestsError

from app.logger import get_logger
from app.models import Cookie, now_iso
from crawlers import api_spec
from crawlers.douyin.resilience import RequestPolicy
from crawlers.exceptions import (
    CircuitOpenError,
    CookieInvalidError,
    NetworkError,
    RateLimitedError,
    SignatureRejectedError,
    SignError,
    VerifyRequiredError,
)
from crawlers.signer import DEFAULT_USER_AGENT

if TYPE_CHECKING:
    from app.repositories import CookieRepository
    from crawlers.signer import Signer
    from crawlers.signer.browser_fallback import BrowserFallbackSigner
    from crawlers.signer.models import SignedRequest

logger = get_logger(__name__)

CookieStatus = Literal["valid", "invalid", "untested"]

DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Referer": api_spec.DEFAULT_REFERER,
    "Origin": api_spec.DEFAULT_ORIGIN,
    "Accept": api_spec.DEFAULT_ACCEPT,
    "Accept-Language": api_spec.DEFAULT_ACCEPT_LANGUAGE,
    "sec-ch-ua": api_spec.DEFAULT_SEC_CH_UA,
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
}

# 风控响应 HTTP 状态码（461/412 统一视为 Cookie 失效/风控）
RISK_STATUS_CODES: frozenset[int] = frozenset({461, 412})

# 滑动验证 HTML 特征
VERIFY_HTML_MARKERS: tuple[str, ...] = (
    "captcha_verify",
    "verify_type",
    "verifydouyin",
    "slide_verify",
)

# 签名拒绝文本特征（HTTP 403）
SIGNATURE_REFUSAL_MARKERS: tuple[str, ...] = (
    "uifid not found",
    "signature not found",
    "sign invalid",
    "sign expired",
    "validate error",
)

MAX_FAIL_COUNT: int = 3
_MAX_CONCURRENT_REQUESTS: int = 3
_RETRY_MAX_ATTEMPTS: int = 3
_RETRY_BASE_DELAY: float = 2.0
_RETRY_403_MAX_ATTEMPTS: int = 3
_RETRY_403_BASE_DELAY: float = 1.0


@dataclass(frozen=True)
class CookieRecord:
    """Cookie 池记录的内存表示。"""

    id: int
    content: str
    label: str | None
    status: CookieStatus
    last_used: str | None
    last_check: str | None
    fail_count: int
    created_at: str


def _cookie_to_record(cookie: Cookie) -> CookieRecord:
    if cookie.id is None:
        raise ValueError("Cookie 未持久化（id=None），不能转换为 CookieRecord")
    return CookieRecord(
        id=cookie.id,
        content=cookie.content,
        label=cookie.label,
        status=cookie.status,  # type: ignore[arg-type]
        last_used=cookie.last_used,
        last_check=cookie.last_check,
        fail_count=cookie.fail_count,
        created_at=cookie.created_at,
    )


def _endpoint_key(url: str) -> str:
    path = urlsplit(url).path or "/"
    return path if path.endswith("/") else path + "/"


class HttpClient:
    """抖音 Web API HTTP 客户端（签名 + Cookie 池 + 风控容错）。"""

    def __init__(
        self,
        cookie_repository: CookieRepository,
        signer: Signer,
        timeout_connect: float = 10.0,
        timeout_read: float = 30.0,
        *,
        policy: RequestPolicy | None = None,
        browser_signer: BrowserFallbackSigner | None = None,
        enable_browser_fallback: bool = True,
    ) -> None:
        self._cookie_repository = cookie_repository
        self._signer = signer
        self._policy = policy or RequestPolicy()
        # 浏览器回退按需懒加载，避免启动阶段加载 CDP/WebSocket 依赖
        self._browser_signer = browser_signer
        self._enable_browser_fallback = enable_browser_fallback
        self._client = AsyncSession(
            impersonate="chrome",
            allow_redirects=False,
            timeout=(timeout_connect, timeout_read),
            headers=dict(DEFAULT_HEADERS),
        )
        self._semaphore = asyncio.Semaphore(_MAX_CONCURRENT_REQUESTS)

    async def close(self) -> None:
        await self._client.close()
        for _ in range(_MAX_CONCURRENT_REQUESTS):
            if self._semaphore.locked():
                self._semaphore.release()

    # === 签名与请求头 ===

    def _sign_native(self, url: str, params: dict, cookie_str: str | None) -> SignedRequest:
        return self._signer.sign(url, params, cookie=cookie_str)

    def _get_browser_signer(self) -> BrowserFallbackSigner | None:
        if self._browser_signer is None and self._enable_browser_fallback:
            from crawlers.signer.browser_fallback import BrowserFallbackSigner

            self._browser_signer = BrowserFallbackSigner()
        return self._browser_signer

    async def _sign_browser(self, url: str, params: dict, cookie_str: str | None) -> SignedRequest:
        browser_signer = self._get_browser_signer()
        if browser_signer is None:
            raise SignError("未启用浏览器签名回退", algorithm="browser")
        return await browser_signer.sign(url, params, cookie_str or "")

    @staticmethod
    def _build_headers(signed: SignedRequest, cookie_str: str | None) -> dict[str, str]:
        headers = dict(DEFAULT_HEADERS)
        headers.update(signed.headers)
        if cookie_str is not None:
            headers["Cookie"] = cookie_str
        return headers

    @staticmethod
    def _signed_url(url: str, signed: SignedRequest) -> str:
        if not signed.query:
            return url
        separator = "&" if "?" in url else "?"
        return f"{url}{separator}{signed.query}"

    # === 请求入口 ===

    async def get(
        self,
        url: str,
        params: dict | None = None,
        use_cookie_pool: bool = True,
        cookie: str | None = None,
    ) -> CurlResponse:
        """发起 GET 请求，自动注入签名、Cookie 与容错策略。"""
        endpoint = _endpoint_key(url)
        if not self._policy.allow_endpoint(endpoint):
            wait = self._policy.breaker.retry_after(endpoint)
            raise CircuitOpenError(f"端点暂时熔断，请 {wait:.0f} 秒后重试")

        params_dict = dict(params or {})
        cookie_record: CookieRecord | None = None
        cookie_str: str | None = None
        if cookie is not None:
            cookie_str = cookie
            identity_key = "explicit"
        elif use_cookie_pool:
            cookie_record = self.get_cookie_from_pool()
            cookie_str = cookie_record.content
            identity_key = f"cookie:{cookie_record.id}"
        else:
            identity_key = "anonymous"

        started = time.perf_counter()
        await self._policy.acquire(identity_key, endpoint)

        signer_name = "native"
        try:
            signed = self._sign_native(url, params_dict, cookie_str)
        except SignError as exc:
            logger.warning("原生签名失败，尝试浏览器回退: %s", exc)
            try:
                signed = await self._sign_browser(url, params_dict, cookie_str)
                signer_name = "browser"
            except Exception as browser_exc:
                self._log_request(
                    endpoint, identity_key, "native", "sign_failed", None, started, 0, 0, str(exc)
                )
                if isinstance(exc, SignError):
                    raise
                raise SignError(f"签名失败: {exc}") from browser_exc
        if getattr(signed, "signer", "native") == "browser":
            signer_name = "browser"

        headers = self._build_headers(signed, cookie_str)
        full_url = self._signed_url(url, signed)

        try:
            response = await self._do_fetch(full_url, headers, endpoint=endpoint)
            response = self._handle_response(
                response,
                cookie_record.id if cookie_record is not None else None,
                identity_key=identity_key,
                endpoint=endpoint,
                signer_name=signer_name,
            )
            self._log_response(response, endpoint, identity_key, signer_name, started)
            return response
        except SignatureRejectedError as exc:
            # 签名拒绝不归因于 Cookie：尝试一次浏览器签名回退
            browser_signer = self._get_browser_signer()
            if signer_name != "browser" and browser_signer is not None:
                logger.warning("原生签名被拒绝，触发浏览器签名回退: %s", exc)
                try:
                    browser_signed = await browser_signer.sign(url, params_dict, cookie_str or "")
                    browser_headers = self._build_headers(browser_signed, cookie_str)
                    browser_url = self._signed_url(url, browser_signed)
                    browser_response = await self._do_fetch(
                        browser_url, browser_headers, endpoint=endpoint
                    )
                    browser_response = self._handle_response(
                        browser_response,
                        cookie_record.id if cookie_record is not None else None,
                        identity_key=identity_key,
                        endpoint=endpoint,
                        signer_name="browser",
                    )
                    self._log_response(browser_response, endpoint, identity_key, "browser", started)
                    return browser_response
                except Exception as browser_exc:
                    logger.warning("浏览器签名回退失败: %s", browser_exc)
                    self._log_request(
                        endpoint,
                        identity_key,
                        signer_name,
                        "signature_rejected",
                        getattr(exc, "status_code", None),
                        started,
                        0,
                        0,
                        str(exc),
                    )
                    raise exc from browser_exc
            self._log_request(
                endpoint,
                identity_key,
                signer_name,
                "signature_rejected",
                getattr(exc, "status_code", None),
                started,
                0,
                0,
                str(exc),
            )
            raise
        except CookieInvalidError:
            self._policy.record_failure(identity_key, endpoint, severe=True)
            # 461/412 且使用 Cookie 池时切换下一条 Cookie 重试一次
            if not use_cookie_pool or cookie is not None:
                self._log_request(
                    endpoint,
                    identity_key,
                    signer_name,
                    "cookie_invalid",
                    None,
                    started,
                    0,
                    0,
                    "cookie invalid",
                )
                raise
            try:
                next_record = self.get_cookie_from_pool()
            except CookieInvalidError:
                self._log_request(
                    endpoint,
                    identity_key,
                    signer_name,
                    "pool_exhausted",
                    None,
                    started,
                    0,
                    0,
                    "no valid cookie",
                )
                raise
            next_identity = f"cookie:{next_record.id}"
            await self._policy.acquire(next_identity, endpoint)
            try:
                next_signed = self._sign_native(url, params_dict, next_record.content)
                next_headers = self._build_headers(next_signed, next_record.content)
                next_url = self._signed_url(url, next_signed)
                retry_response = await self._do_fetch(next_url, next_headers, endpoint=endpoint)
                retry_response = self._handle_response(
                    retry_response,
                    next_record.id,
                    identity_key=next_identity,
                    endpoint=endpoint,
                    signer_name=signer_name,
                )
                self._log_response(retry_response, endpoint, next_identity, signer_name, started)
                return retry_response
            except (RateLimitedError, NetworkError, VerifyRequiredError, CookieInvalidError) as exc:
                self._policy.record_failure(next_identity, endpoint, severe=True)
                self._log_request(
                    endpoint,
                    next_identity,
                    signer_name,
                    "failed",
                    getattr(exc, "status_code", None),
                    started,
                    0,
                    1,
                    str(exc),
                )
                raise
        except (RateLimitedError, NetworkError, VerifyRequiredError) as exc:
            self._policy.record_failure(identity_key, endpoint, severe=True)
            self._log_request(
                endpoint,
                identity_key,
                signer_name,
                "failed",
                getattr(exc, "status_code", None),
                started,
                0,
                0,
                str(exc),
            )
            raise

    async def _do_fetch(
        self,
        url_with_query: str,
        headers: dict[str, str],
        *,
        endpoint: str | None = None,
    ) -> CurlResponse:
        """带重试与退避的底层请求（429/403/网络异常）。"""
        last_exc: BaseException | None = None
        max_attempts = max(_RETRY_MAX_ATTEMPTS, _RETRY_403_MAX_ATTEMPTS)
        for attempt in range(1, max_attempts + 1):
            async with self._semaphore:
                try:
                    response = await self._client.get(url_with_query, headers=headers)
                except CurlRequestsError as exc:
                    last_exc = exc
                    logger.warning(
                        "请求失败 (attempt %d/%d): endpoint=%s error=%s",
                        attempt,
                        _RETRY_MAX_ATTEMPTS,
                        endpoint or url_with_query,
                        type(exc).__name__,
                    )
                    if attempt < _RETRY_MAX_ATTEMPTS:
                        wait = _RETRY_BASE_DELAY * (2 ** (attempt - 1))
                        logger.info("指数退避等待 %.1f 秒后重试", wait)
                        await asyncio.sleep(wait)
                        continue
                    raise NetworkError(
                        f"网络请求失败（重试 {_RETRY_MAX_ATTEMPTS} 次耗尽）: {exc}"
                    ) from exc
                except asyncio.CancelledError:
                    logger.info("请求被取消: endpoint=%s", endpoint or url_with_query)
                    raise

            status = response.status_code
            if status == 403 and self._is_signature_refusal(response):
                return response
            if status == 429:
                last_exc = RateLimitedError(
                    f"HTTP 429 限流（attempt {attempt}/{_RETRY_MAX_ATTEMPTS}）"
                )
                retry_after = self._parse_retry_after(response)
                wait = (
                    retry_after
                    if retry_after is not None
                    else _RETRY_BASE_DELAY * (2 ** (attempt - 1))
                )
                if attempt < _RETRY_MAX_ATTEMPTS:
                    await asyncio.sleep(wait)
                    continue
                raise RateLimitedError(f"请求过于频繁，重试 {_RETRY_MAX_ATTEMPTS} 次耗尽")
            if status == 403:
                last_exc = NetworkError("HTTP 403 错误响应")
                retry_after = self._parse_retry_after(response)
                wait = (
                    retry_after
                    if retry_after is not None
                    else _RETRY_403_BASE_DELAY * (2 ** (attempt - 1))
                )
                if attempt < _RETRY_403_MAX_ATTEMPTS:
                    await asyncio.sleep(wait)
                    continue
                raise NetworkError("HTTP 403 错误响应")
            return response
        if last_exc is not None:
            raise last_exc
        raise NetworkError(f"请求失败（重试 {_RETRY_MAX_ATTEMPTS} 次耗尽）")

    @staticmethod
    def _parse_retry_after(response: CurlResponse) -> float | None:
        retry_after = response.headers.get("retry-after")
        if retry_after is None:
            return None
        try:
            return float(retry_after)
        except (TypeError, ValueError):
            return None

    # === 响应分类 ===

    def _handle_response(
        self,
        response: CurlResponse,
        cookie_id: int | None,
        *,
        identity_key: str | None = None,
        endpoint: str = "",
        signer_name: str = "native",
    ) -> CurlResponse:
        status = response.status_code

        if status == 403 and self._is_signature_refusal(response):
            raise SignatureRejectedError("请求签名被抖音拒绝（可能缺少 uifid 或签名失效）")

        if status in RISK_STATUS_CODES:
            if cookie_id is not None:
                self.report_cookie_fail(cookie_id)
            raise CookieInvalidError(f"Cookie 失效或被风控（HTTP {status}）")

        if status == 429:
            if cookie_id is not None:
                self.report_cookie_fail(cookie_id)
            raise RateLimitedError("请求过于频繁，触发限流（HTTP 429）")

        if status == 200 and self._is_verify_response(response):
            if cookie_id is not None:
                self.report_cookie_fail(cookie_id)
            raise VerifyRequiredError("抖音要求安全验证")

        if status == 200 and self._is_empty_json_response(response):
            raise SignatureRejectedError("抖音返回空响应（可能为签名被拒绝或风控）")

        if status == 200:
            if cookie_id is not None:
                self.report_cookie_success(cookie_id)
            if endpoint:
                self._policy.record_success(identity_key or "anonymous", endpoint)
            return response

        if 300 <= status <= 399:
            return response

        logger.warning("HTTP 错误响应 %d: endpoint=%s", status, endpoint)
        raise NetworkError(f"HTTP {status} 错误响应")

    @classmethod
    def _is_empty_json_response(cls, response: CurlResponse) -> bool:
        """JSON 接口返回 200 但响应体为空（典型签名/风控软拒绝）。"""
        headers = getattr(response, "headers", None)
        content_type = ""
        if headers is not None and hasattr(headers, "get"):
            content_type = (
                headers.get("content-type") or headers.get("Content-Type") or ""
            ).lower()
        if "json" not in content_type and "text/" not in content_type:
            return False
        try:
            content = getattr(response, "content", None)
            if isinstance(content, (bytes, bytearray)):
                return len(content) == 0
            if isinstance(content, str):
                return not content.strip()
            text = getattr(response, "text", None)
            if isinstance(text, str):
                return not text.strip()
        except (UnicodeDecodeError, ValueError):
            return False
        return False

    @staticmethod
    def _is_signature_refusal(response: CurlResponse) -> bool:
        try:
            if response.status_code != 403:
                return False
            text = response.text
        except Exception:
            return False
        if not isinstance(text, str):
            return False
        lowered = text.lower()
        return any(marker in lowered for marker in SIGNATURE_REFUSAL_MARKERS)

    @staticmethod
    def _is_verify_response(response: CurlResponse) -> bool:
        content_type = (response.headers.get("content-type", "") or "").lower()
        if "application/json" in content_type:
            return False
        if "html" not in content_type and "text" not in content_type:
            return False
        try:
            text = response.text
        except (UnicodeDecodeError, ValueError):
            return False
        return isinstance(text, str) and any(marker in text for marker in VERIFY_HTML_MARKERS)

    # === 结构化日志 ===

    def _log_response(
        self,
        response: CurlResponse,
        endpoint: str,
        identity_key: str,
        signer_name: str,
        started: float,
    ) -> None:
        try:
            content = getattr(response, "content", b"")
            size = len(content) if isinstance(content, (bytes, bytearray)) else 0
        except Exception:
            size = 0
        outcome = "ok" if response.status_code == 200 else f"http_{response.status_code}"
        self._log_request(
            endpoint,
            identity_key,
            signer_name,
            outcome,
            response.status_code,
            started,
            size,
            0,
            None,
        )

    def _log_request(
        self,
        endpoint: str,
        identity_key: str,
        signer_name: str,
        outcome: str,
        status: int | None,
        started: float,
        size: int,
        retries: int,
        error: str | None,
    ) -> None:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        grade = (
            self._policy.identity_grade(identity_key)
            if identity_key.startswith("cookie:")
            else "n/a"
        )
        logger.info(
            "douyin.request endpoint=%s identity=%s grade=%s signer=%s status=%s "
            "outcome=%s elapsed_ms=%.1f bytes=%d retries=%d error=%s",
            endpoint,
            identity_key,
            grade,
            signer_name,
            status if status is not None else "-",
            outcome,
            elapsed_ms,
            size,
            retries,
            error or "-",
        )

    # === Cookie 池管理 ===

    def get_cookie_from_pool(self) -> CookieRecord:
        """按身份健康分优先、其次最久未用，取一条有效 Cookie。"""
        if hasattr(self._cookie_repository, "get_all"):
            cookies = [
                c
                for c in self._cookie_repository.get_all()
                if c.status == "valid" and c.id is not None
            ]
            if not cookies:
                raise CookieInvalidError("Cookie 池无可用 Cookie")
            cookies.sort(
                key=lambda c: (
                    -self._policy.health.score(f"cookie:{c.id}"),
                    c.last_used is not None,
                    c.last_used or "",
                    c.id or 0,
                )
            )
            cookie = cookies[0]
            self._cookie_repository.update_last_used(cookie.id, now_iso())
        else:  # pragma: no cover - 兼容精简 mock
            cookie = self._cookie_repository.get_valid()
            if cookie is None:
                raise CookieInvalidError("Cookie 池无可用 Cookie")
            self._cookie_repository.update_last_used(cookie.id, now_iso())
        return _cookie_to_record(cookie)

    def report_cookie_fail(self, cookie_id: int) -> None:
        cookie = self._cookie_repository.get_by_id(cookie_id)
        if cookie is None:
            logger.warning("上报 Cookie 失败：id=%s 不存在", cookie_id)
            return
        new_fail_count = cookie.fail_count + 1
        self._cookie_repository.update_fail_count(cookie_id, new_fail_count)
        if new_fail_count >= MAX_FAIL_COUNT:
            self._cookie_repository.update_status(cookie_id, "invalid")
            logger.warning("Cookie id=%s 连续失败 %d 次，标记为 invalid", cookie_id, new_fail_count)

    def report_cookie_success(self, cookie_id: int) -> None:
        self._cookie_repository.update_fail_count(cookie_id, 0)
        self._cookie_repository.update_last_used(cookie_id, now_iso())

    def check_all_cookies_invalid(self) -> bool:
        return self._cookie_repository.get_valid() is None


# === 分页限速 ===
_PAGINATION_THROTTLE_MIN: float = 0.3
_PAGINATION_THROTTLE_MAX: float = 0.8


async def pagination_throttle(
    min_delay: float = _PAGINATION_THROTTLE_MIN,
    max_delay: float = _PAGINATION_THROTTLE_MAX,
) -> None:
    """分页请求间随机限速，降低短时请求脉冲。"""
    import random

    low, high = min_delay, max(max_delay, min_delay + 0.01)
    await asyncio.sleep(random.uniform(low, high))

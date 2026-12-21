"""无头浏览器签名回退（本机 Edge / Chrome，最小 CDP 协议）。

仅在原生 Python 签名被平台以签名拒绝特征拒绝时触发：启动本机浏览器无头
实例，打开抖音首页让页面自带 SDK 接管 ``fetch``，捕获页面对目标 API 发出的
已签名请求 URL 与签名请求头，回传给 HttpClient 重试一次。不用于绕过验证码。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

from app.logger import get_logger
from crawlers.exceptions import SignError
from crawlers.signer.models import SignedRequest
from crawlers.signer.websign import parse_cookie_string

try:  # websockets >= 13
    from websockets.asyncio.client import connect as _ws_connect
except ImportError:  # pragma: no cover - 兼容旧版本
    from websockets import connect as _ws_connect  # type: ignore[no-redef]

logger = get_logger(__name__)

_DEFAULT_TIMEOUT = 25.0
_DEVTOOLS_PORT_WAIT = 10.0
_READY_WAIT = 8.0
_PAGE_ORIGIN = "https://www.douyin.com/"


def find_browser_executable() -> str | None:
    """定位本机可用的 Chromium 内核浏览器（优先环境变量指定）。"""
    configured = os.environ.get("VGT_BROWSER_PATH", "").strip()
    if configured and Path(configured).is_file():
        return configured
    candidates: list[str] = []
    if os.name == "nt":
        for env_name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env_name)
            if not base:
                continue
            candidates.extend(
                [
                    str(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
                    str(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"),
                ]
            )
    for name in ("msedge", "chrome", "chromium", "google-chrome", "chromium-browser"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _cookie_params(cookie_header: str) -> list[dict[str, str]]:
    cookies = []
    for name, value in parse_cookie_string(cookie_header).items():
        if not name:
            continue
        cookies.append({"name": name, "value": value, "url": _PAGE_ORIGIN})
    return cookies


def _extract_signature_headers(headers: Mapping[str, str]) -> dict[str, str]:
    wanted = {"uifid", "x-secsdk-web-signature", "x-secsdk-web-expire"}
    result: dict[str, str] = {}
    for key, value in headers.items():
        lowered = key.lower()
        if lowered in wanted and value:
            result[lowered] = str(value)
    return result


def _capture_signed_request(
    target_url: str,
    requests: list[dict],
) -> SignedRequest | None:
    """从页面捕获到的请求中挑选目标 API 的已签名请求。"""
    target = urlsplit(target_url)
    target_path = target.path.rstrip("/") or "/"
    matches: list[dict] = []
    for request in requests:
        raw_url = request.get("url", "")
        if not isinstance(raw_url, str):
            continue
        parsed = urlsplit(raw_url)
        if (parsed.path.rstrip("/") or "/") != target_path:
            continue
        matches.append(request)
    if not matches:
        return None
    # 优先选择带签名参数的请求（取最后一条，避免预检/重定向）
    signed = [
        req
        for req in matches
        if "a_bogus=" in str(req.get("url", ""))
        or "x-secsdk-web-signature=" in str(req.get("url", ""))
    ]
    chosen = (signed or matches)[-1]
    captured_url = str(chosen.get("url", ""))
    query = urlsplit(captured_url).query
    if "a_bogus=" not in query and "x-secsdk-web-signature=" not in query:
        return None
    params = {key: value for key, value in parse_qsl(query, keep_blank_values=True)}
    headers = _extract_signature_headers(chosen.get("headers") or {})
    return SignedRequest(
        query=query,
        params=params,
        headers=headers,
        signer="browser",
        algorithm="browser",
    )


class BrowserFallbackSigner:
    """通过本机无头浏览器获取页面 SDK 生成的签名请求。"""

    def __init__(self, timeout: float = _DEFAULT_TIMEOUT) -> None:
        self._timeout = timeout

    async def sign(
        self,
        url: str,
        params: Mapping[str, str],
        cookie: str,
    ) -> SignedRequest:
        browser = find_browser_executable()
        if browser is None:
            raise SignError("未找到 Edge/Chrome，无法执行浏览器签名回退", algorithm="browser")
        temp_dir = tempfile.mkdtemp(prefix="vgt-browser-")
        proc: asyncio.subprocess.Process | None = None
        port: int | None = None
        try:
            proc = await self._launch_browser(browser, temp_dir)
            port = await self._wait_devtools_port(temp_dir, proc)
            ws_url = await self._page_websocket(port)
            target_path = urlsplit(url).path or "/"
            query = urlencode(dict(params))
            relative = f"{target_path}?{query}" if query else target_path
            async with _ws_connect(
                ws_url,
                open_timeout=self._timeout,
                close_timeout=2,
                max_size=16 * 1024 * 1024,
            ) as ws:
                cdp = _CDPClient(ws, timeout=self._timeout)
                await cdp.call("Network.enable")
                await cdp.call("Page.enable")
                cookies = _cookie_params(cookie)
                if cookies:
                    await cdp.call("Network.setCookies", {"cookies": cookies})
                await cdp.call("Page.navigate", {"url": _PAGE_ORIGIN})
                await self._wait_page_ready(cdp)
                await asyncio.sleep(0.6)
                cdp.events.clear()
                expression = (
                    "(async () => { try { const r = await fetch("
                    + json.dumps(relative)
                    + ", {method: 'GET', credentials: 'include'}); await r.text();"
                    " return {ok: r.ok, status: r.status}; } catch (e) {"
                    " return {error: String(e)}; } })()"
                )
                await cdp.call(
                    "Runtime.evaluate",
                    {
                        "expression": expression,
                        "awaitPromise": True,
                        "returnByValue": True,
                    },
                )
                request_events = cdp.events
            captured = _capture_signed_request(url, request_events)
            if captured is None:
                raise SignError("浏览器回退未捕获到已签名请求", algorithm="browser")
            return captured
        finally:
            if port is not None:
                await self._close_browser(port)
            if proc is not None:
                await self._stop_browser(proc)
            shutil.rmtree(temp_dir, ignore_errors=True)

    async def _launch_browser(self, executable: str, temp_dir: str) -> asyncio.subprocess.Process:
        args = [
            executable,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--disable-sync",
            "--disable-dev-shm-usage",
            "--remote-debugging-port=0",
            "--remote-allow-origins=*",
            f"--user-data-dir={temp_dir}",
            "--window-size=1920,1080",
            "about:blank",
        ]
        return await asyncio.create_subprocess_exec(
            *args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    async def _wait_devtools_port(self, temp_dir: str, proc: asyncio.subprocess.Process) -> int:
        port_file = Path(temp_dir) / "DevToolsActivePort"
        deadline = time.monotonic() + _DEVTOOLS_PORT_WAIT
        while time.monotonic() < deadline:
            if port_file.is_file():
                try:
                    first = port_file.read_text(encoding="utf-8").splitlines()[0].strip()
                    if first.isdigit():
                        return int(first)
                except (OSError, IndexError):
                    pass
            if proc.returncode not in (None, 0):
                raise SignError(
                    f"浏览器启动失败（退出码 {proc.returncode}）",
                    algorithm="browser",
                )
            await asyncio.sleep(0.1)
        raise SignError("等待浏览器调试端口超时", algorithm="browser")

    async def _page_websocket(self, port: int) -> str:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"http://127.0.0.1:{port}/json/list")
                targets = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise SignError(f"无法读取浏览器调试目标: {exc}", algorithm="browser") from exc
        pages = [
            item
            for item in targets
            if isinstance(item, dict)
            and item.get("type") == "page"
            and item.get("webSocketDebuggerUrl")
        ]
        if not pages:
            raise SignError("浏览器无可用页面调试目标", algorithm="browser")
        return str(pages[0]["webSocketDebuggerUrl"])

    async def _wait_page_ready(self, cdp: _CDPClient) -> None:
        deadline = time.monotonic() + _READY_WAIT
        while time.monotonic() < deadline:
            result = await cdp.call(
                "Runtime.evaluate",
                {"expression": "document.readyState", "returnByValue": True},
            )
            if (result.get("result") or {}).get("value") == "complete":
                return
            await asyncio.sleep(0.2)
        raise SignError("等待抖音首页加载超时", algorithm="browser")

    @staticmethod
    async def _close_browser(port: int) -> None:
        """通过浏览器级 CDP 关闭整棵浏览器进程树。"""
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                response = await client.get(f"http://127.0.0.1:{port}/json/version")
                ws_url = str(response.json().get("webSocketDebuggerUrl") or "")
            if not ws_url:
                return
            async with _ws_connect(ws_url, open_timeout=2.0, close_timeout=1.0) as ws:
                await ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
        except Exception:
            pass

    @staticmethod
    async def _stop_browser(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()


class _CDPClient:
    """最小 CDP 请求/事件收发器。"""

    def __init__(self, ws, timeout: float) -> None:
        self._ws = ws
        self._timeout = timeout
        self._seq = 0
        self.events: list[dict] = []

    async def call(self, method: str, params: dict | None = None) -> dict:
        self._seq += 1
        request_id = self._seq
        await self._ws.send(
            json.dumps({"id": request_id, "method": method, "params": params or {}})
        )
        while True:
            raw = await asyncio.wait_for(self._ws.recv(), timeout=self._timeout)
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", "replace")
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            if message.get("id") == request_id:
                if "error" in message:
                    raise SignError(
                        f"CDP {method} 失败: {message['error']}",
                        algorithm="browser",
                    )
                return message.get("result") or {}
            if message.get("method") == "Network.requestWillBeSent":
                request = (message.get("params") or {}).get("request") or {}
                if isinstance(request, dict):
                    self.events.append(request)


__all__ = [
    "BrowserFallbackSigner",
    "find_browser_executable",
]

"""抖音 ``x-secsdk-web-signature`` 与访客参数构造（独立实现）。

签名事实：对完整查询串（不含最终签名字段）按 URLSearchParams 规则编码后，
计算 ``md5(f"{uifid}_{timestamp}_{SALT}_{query}")``，并把结果作为查询参数
与请求头同时发送；访客参数 ``verifyFp`` / ``fp`` 取自 Cookie ``s_v_web_id``。
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Iterable, Mapping
from urllib.parse import quote, unquote

SALT = "A96D855A08C0A9707F8BEF0D9A527E4E"

UIFID_COOKIE_NAMES: tuple[str, ...] = (
    "uifid",
    "uifid_temp",
    "uifidtemp",
    "UIFID",
    "UIFID_TEMP",
    "UIFIDTEMP",
)
VERIFY_FP_COOKIE = "s_v_web_id"
SIGNATURE_PARAM = "x-secsdk-web-signature"
UIFID_PARAM = "uifid"
TIMESTAMP_PARAM = "timestamp"
VERIFY_FP_PARAMS: tuple[str, str] = ("verifyFp", "fp")
EXPIRE_HEADER = "x-secsdk-web-expire"


def parse_cookie_string(cookie_header: str | None) -> dict[str, str]:
    """将浏览器请求头里的 Cookie 字符串解析为名称→值字典。"""
    jar: dict[str, str] = {}
    if not cookie_header:
        return jar
    for part in cookie_header.split(";"):
        name, sep, value = part.strip().partition("=")
        if not sep:
            continue
        name = name.strip()
        if not name:
            continue
        # 同名 Cookie 保留第一次出现（浏览器通常把最具体域放前面）
        jar.setdefault(name, value.strip())
    return jar


def pick_uifid(cookies: Mapping[str, str] | None) -> str | None:
    """按 SDK 查找顺序从 Cookie 字典取访客标识。"""
    for name in UIFID_COOKIE_NAMES:
        value = (cookies or {}).get(name)
        if value:
            return value
    return None


def _url_search_params_quote(value: str) -> str:
    """按 URLSearchParams 习惯编码：! ' ( ) * - . _ ~ 外的字符转义。"""
    return quote(str(value), safe="*-._")


def encode_pairs(pairs: Iterable[tuple[str, str]]) -> str:
    return "&".join(
        f"{_url_search_params_quote(key)}={_url_search_params_quote(value)}" for key, value in pairs
    )


def _split_pair(part: str) -> tuple[str, str]:
    name, _, value = part.partition("=")
    return unquote(name), unquote(value)


def sign_pairs(
    pairs: list[tuple[str, str]],
    uifid: str,
    *,
    timestamp: int | None = None,
) -> tuple[str, str, dict[str, str]]:
    """返回 ``(完整查询串, 签名, 附加请求头)``。"""
    stamp = str(int(time.time() if timestamp is None else timestamp))
    covered = list(pairs)
    if not any(name == UIFID_PARAM for name, _ in covered):
        covered.append((UIFID_PARAM, uifid))
    covered.append((TIMESTAMP_PARAM, stamp))
    query = encode_pairs(covered)
    signature = hashlib.md5(f"{uifid}_{stamp}_{SALT}_{query}".encode()).hexdigest()
    headers = {
        UIFID_PARAM: uifid,
        SIGNATURE_PARAM: signature,
        EXPIRE_HEADER: stamp,
    }
    return f"{query}&{SIGNATURE_PARAM}={signature}", signature, headers


def add_visitor_signature(
    query: str,
    cookies: Mapping[str, str],
    *,
    timestamp: int | None = None,
) -> tuple[str, dict[str, str], dict[str, str]]:
    """在已有查询串后追加访客参数与网页签名。

    返回 ``(签名后的查询串, 追加的查询参数, 追加的请求头)``；Cookie 中没有
    访客标识时原样返回，不凭空编造。
    """
    uifid = pick_uifid(cookies)
    if not uifid:
        return query, {}, {}
    pairs = [_split_pair(part) for part in query.split("&") if part]
    added: dict[str, str] = {}
    verify_fp = cookies.get(VERIFY_FP_COOKIE)
    if verify_fp:
        for name in VERIFY_FP_PARAMS:
            pairs.append((name, verify_fp))
            added[name] = verify_fp
    signed_query, signature, headers = sign_pairs(pairs, uifid, timestamp=timestamp)
    added[UIFID_PARAM] = uifid
    added[SIGNATURE_PARAM] = signature
    added[TIMESTAMP_PARAM] = headers[EXPIRE_HEADER]
    return signed_query, added, headers


__all__ = [
    "EXPIRE_HEADER",
    "SALT",
    "SIGNATURE_PARAM",
    "TIMESTAMP_PARAM",
    "UIFID_COOKIE_NAMES",
    "UIFID_PARAM",
    "VERIFY_FP_COOKIE",
    "VERIFY_FP_PARAMS",
    "add_visitor_signature",
    "encode_pairs",
    "parse_cookie_string",
    "pick_uifid",
    "sign_pairs",
]

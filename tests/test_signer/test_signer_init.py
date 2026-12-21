"""Signer 聚合入口测试：查询串、访客参数与网页签名。"""

from __future__ import annotations

import hashlib
from urllib.parse import parse_qsl

import pytest

from crawlers.exceptions import SignError
from crawlers.signer import DEFAULT_USER_AGENT, SignedRequest, Signer
from crawlers.signer.websign import SALT

pytestmark = pytest.mark.signer

_URL = "https://www.douyin.com/aweme/v1/web/aweme/detail/"
_PARAMS = {"aweme_id": "7000000000000000001", "aid": "6383"}


def _keys(query: str) -> list[str]:
    return [key for key, _ in parse_qsl(query, keep_blank_values=True)]


class TestSignerSign:
    def test_returns_signed_request(self) -> None:
        result = Signer().sign(_URL, _PARAMS)
        assert isinstance(result, SignedRequest)
        assert result.signer == "native"
        assert result.algorithm == "a_bogus"
        assert set(result.params) == {"msToken", "a_bogus"}
        assert result.headers == {}

    def test_query_contains_business_and_signature_params(self) -> None:
        result = Signer().sign(_URL, _PARAMS)
        pairs = dict(parse_qsl(result.query, keep_blank_values=True))
        assert pairs["aweme_id"] == "7000000000000000001"
        assert pairs["aid"] == "6383"
        assert pairs["msToken"] == result.params["msToken"]
        assert pairs["a_bogus"] == result.params["a_bogus"]
        assert len(pairs["msToken"]) == 172
        assert pairs["a_bogus"]

    def test_different_calls_different_random_ms_token(self) -> None:
        first = Signer().sign(_URL, _PARAMS)
        second = Signer().sign(_URL, _PARAMS)
        assert first.params["msToken"] != second.params["msToken"]

    def test_explicit_user_agent_and_empty_ua(self) -> None:
        signer = Signer(user_agent="Mozilla/5.0 Custom Chrome/130.0.0.0")
        assert signer.sign(_URL, _PARAMS).query
        with pytest.raises(SignError):
            Signer(user_agent="").sign(_URL, _PARAMS)

    def test_empty_params_succeeds(self) -> None:
        result = Signer().sign(_URL, {})
        pairs = dict(parse_qsl(result.query, keep_blank_values=True))
        assert "msToken" in pairs and "a_bogus" in pairs

    def test_none_params_raises(self) -> None:
        with pytest.raises(SignError):
            Signer().sign(_URL, None)  # type: ignore[arg-type]

    def test_signer_constants(self) -> None:
        assert Signer.DEFAULT_USER_AGENT == DEFAULT_USER_AGENT
        assert "Chrome/130" in DEFAULT_USER_AGENT


class TestSignerWithCookie:
    COOKIE = (
        "msToken=cookie-ms-token; s_v_web_id=verify_cookie_visitor; "
        "UIFID_TEMP=uifid-from-browser; ttwid=1%7Cabc"
    )

    def test_uses_cookie_ms_token_and_visitor_params(self) -> None:
        result = Signer().sign(_URL, _PARAMS, cookie=self.COOKIE)
        pairs = dict(parse_qsl(result.query, keep_blank_values=True))
        assert pairs["msToken"] == "cookie-ms-token"
        assert pairs["verifyFp"] == "verify_cookie_visitor"
        assert pairs["fp"] == "verify_cookie_visitor"
        assert pairs["uifid"] == "uifid-from-browser"
        assert pairs["timestamp"].isdigit()
        assert len(pairs["x-secsdk-web-signature"]) == 32
        assert result.headers["uifid"] == "uifid-from-browser"
        assert result.headers["x-secsdk-web-expire"] == pairs["timestamp"]
        assert result.headers["x-secsdk-web-signature"] == pairs["x-secsdk-web-signature"]

    def test_parameter_order_matches_web_sdk(self) -> None:
        query = Signer().sign(_URL, _PARAMS, cookie=self.COOKIE).query
        keys = _keys(query)
        positions = [
            keys.index("aweme_id"),
            keys.index("msToken"),
            keys.index("a_bogus"),
            keys.index("verifyFp"),
            keys.index("fp"),
            keys.index("uifid"),
            keys.index("timestamp"),
            keys.index("x-secsdk-web-signature"),
        ]
        assert positions == sorted(positions)

    def test_web_signature_covers_query_before_signature(self) -> None:
        query = Signer().sign(_URL, _PARAMS, cookie=self.COOKIE).query
        covered, _, signature = query.rpartition("&x-secsdk-web-signature=")
        stamp = dict(parse_qsl(covered))["timestamp"]
        expected = hashlib.md5(f"uifid-from-browser_{stamp}_{SALT}_{covered}".encode()).hexdigest()
        assert signature == expected

    def test_without_uifid_cookie_skips_web_signature(self) -> None:
        result = Signer().sign(_URL, _PARAMS, cookie="s_v_web_id=verify_cookie_visitor; ttwid=1")
        pairs = dict(parse_qsl(result.query, keep_blank_values=True))
        assert "verifyFp" not in pairs
        assert "uifid" not in pairs
        assert "x-secsdk-web-signature" not in pairs
        assert result.headers == {}


class TestSignerHelpers:
    def test_generate_helpers(self) -> None:
        signer = Signer()
        assert len(signer.generate_ms_token()) == 172
        assert signer.generate_verify_fp().startswith("verify_")

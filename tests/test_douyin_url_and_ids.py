"""抖音 ID 校验与新版链接解析测试。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from crawlers.douyin.ids import is_valid_aweme_id, is_valid_sec_user_id, require_aweme_id
from crawlers.douyin.url_parser import URLParser, is_douyin_host, is_douyin_url
from crawlers.exceptions import InvalidAwemeIdError, InvalidURLFormatError

VALID_ID = "7000000000000000001"
VALID_ID_2 = "7000000000000000002"
VALID_MIX = "7000000000000000003"
SEC_UID = "MS4wLjABAAAA_synthetic_author_0001"


@pytest.fixture
def mock_http_client() -> MagicMock:
    client = MagicMock(name="HttpClient")
    client.get = AsyncMock(name="HttpClient.get")
    return client


@pytest.fixture
def parser(mock_http_client: MagicMock) -> URLParser:
    return URLParser(mock_http_client)


class TestIds:
    @pytest.mark.parametrize("value", [VALID_ID, VALID_ID_2, "  " + VALID_ID + "  "])
    def test_valid_aweme_ids(self, value: str) -> None:
        assert is_valid_aweme_id(value)

    @pytest.mark.parametrize(
        "value",
        ["", "abc", "123", "0", "-7000000000000000001", "9" * 21, "9999999999999999999"],
    )
    def test_invalid_aweme_ids(self, value: str) -> None:
        assert not is_valid_aweme_id(value)

    def test_require_aweme_id_normalizes(self) -> None:
        assert require_aweme_id(f"  {VALID_ID} ") == VALID_ID

    def test_require_aweme_id_raises(self) -> None:
        with pytest.raises(InvalidAwemeIdError, match="mix_id"):
            require_aweme_id("123", field="mix_id")

    def test_sec_user_id_rules(self) -> None:
        assert is_valid_sec_user_id(SEC_UID)
        assert not is_valid_sec_user_id("short")
        assert not is_valid_sec_user_id("has space inside value")
        assert not is_valid_sec_user_id("x" * 300)


class TestHostValidation:
    def test_allowed_hosts(self) -> None:
        assert is_douyin_host("v.douyin.com")
        assert is_douyin_host("www.douyin.com.")
        assert is_douyin_host("V.DOUYIN.COM")
        assert is_douyin_host("www.iesdouyin.com")
        assert not is_douyin_host("douyin.com.evil.com")
        assert not is_douyin_host("evildouyin.com")
        assert not is_douyin_host(None)

    def test_is_douyin_url_security(self) -> None:
        assert is_douyin_url("https://v.douyin.com/abc/")
        assert is_douyin_url("HTTPS://WWW.DOUYIN.COM/video/1")
        assert not is_douyin_url("ftp://v.douyin.com/x")
        assert not is_douyin_url("https://v.douyin.com:443@evil.com/x")
        assert not is_douyin_url("https://v.douyin.com:8443/x")
        assert not is_douyin_url("https://v.douyin.com:abc/x")
        assert not is_douyin_url("not-a-url")


class TestLinkRecognition:
    @pytest.mark.parametrize(
        ("text", "aweme_id", "hint"),
        [
            (f"https://www.douyin.com/video/{VALID_ID}", VALID_ID, None),
            (f"https://www.iesdouyin.com/share/video/{VALID_ID}/?region=CN", VALID_ID, None),
            (f"https://www.douyin.com/note/{VALID_ID}", VALID_ID, "image_set"),
            (f"https://www.iesdouyin.com/share/note/{VALID_ID}/", VALID_ID, "image_set"),
            (f"https://www.douyin.com/slides/{VALID_ID}", VALID_ID, "image_set"),
            (f"https://www.douyin.com/share/slides/{VALID_ID}", VALID_ID, "image_set"),
            (f"https://www.douyin.com/vsdetail/{VALID_ID}", VALID_ID, None),
            (f"https://www.douyin.com/jingxuan?modal_id={VALID_ID}", VALID_ID, None),
            (f"https://www.douyin.com/discover?modal_id={VALID_ID}", VALID_ID, None),
            (f"https://www.douyin.com/video/{VALID_ID}?vid={VALID_ID_2}", VALID_ID_2, None),
            (f"https://www.douyin.com/user/{SEC_UID}?modal_id={VALID_ID}", VALID_ID, None),
            (
                f"https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id={VALID_ID}",
                VALID_ID,
                None,
            ),
        ],
    )
    async def test_video_routes(
        self, parser: URLParser, text: str, aweme_id: str, hint: str | None
    ) -> None:
        parsed = await parser.parse(text)
        assert parsed.type == "video"
        assert parsed.aweme_id == aweme_id
        assert parsed.content_hint == hint

    async def test_bare_aweme_id(self, parser: URLParser) -> None:
        parsed = await parser.parse(f"  {VALID_ID}  ")
        assert parsed.type == "video"
        assert parsed.aweme_id == VALID_ID
        assert parsed.url == f"https://www.douyin.com/video/{VALID_ID}"
        assert parsed.original_text == f"  {VALID_ID}  "

    @pytest.mark.parametrize(
        "text",
        [
            f"https://www.douyin.com/user/{SEC_UID}",
            f"https://www.iesdouyin.com/share/user/{SEC_UID}",
            f"https://www.iesdouyin.com/share/user/?sec_uid={SEC_UID}",
            f"https://www.douyin.com/share/user?sec_user_id={SEC_UID}",
            f"https://www.douyin.com/aweme/v1/web/user/profile/other/?sec_user_id={SEC_UID}",
        ],
    )
    async def test_user_routes(self, parser: URLParser, text: str) -> None:
        parsed = await parser.parse(text)
        assert parsed.type == "user_home"
        assert parsed.sec_user_id == SEC_UID
        assert parsed.aweme_id is None

    @pytest.mark.parametrize(
        "text",
        [
            f"https://www.douyin.com/collection/{VALID_MIX}",
            f"https://www.douyin.com/mix/{VALID_MIX}",
            f"https://www.douyin.com/discover?mix_id={VALID_MIX}",
        ],
    )
    async def test_mix_routes(self, parser: URLParser, text: str) -> None:
        parsed = await parser.parse(text)
        assert parsed.type == "mix"
        assert parsed.mix_id == VALID_MIX
        assert parsed.aweme_id is None

    async def test_video_path_wins_over_mix_id_query(self, parser: URLParser) -> None:
        parsed = await parser.parse(f"https://www.douyin.com/video/{VALID_ID}?mix_id={VALID_MIX}")
        assert parsed.type == "video"
        assert parsed.aweme_id == VALID_ID
        assert parsed.mix_id is None

    async def test_share_text_with_embedded_link(self, parser: URLParser) -> None:
        text = "7.99 复制打开抖音，看看【作者的作品】 https://v.douyin.com/AbCd123/ 更多精彩"
        mock_response = MagicMock(headers={"location": f"https://www.douyin.com/video/{VALID_ID}"})
        mock_response.url = "https://v.douyin.com/AbCd123/"
        parser._http_client.get.return_value = mock_response
        parsed = await parser.parse(text)
        assert parsed.type == "video"
        assert parsed.aweme_id == VALID_ID
        assert parsed.original_text == text

    async def test_invalid_aweme_id_rejected_locally(self, parser: URLParser) -> None:
        for text in ("123", "https://www.douyin.com/video/123"):
            with pytest.raises(InvalidAwemeIdError):
                await parser.parse(text)
        parser._http_client.get.assert_not_awaited()

    async def test_invalid_mix_and_user_ids(self, parser: URLParser) -> None:
        with pytest.raises(InvalidAwemeIdError):
            await parser.parse("https://www.douyin.com/collection/123")
        with pytest.raises(InvalidURLFormatError, match="用户主页 ID"):
            await parser.parse("https://www.douyin.com/user/bad id")

    async def test_invalid_inputs(self, parser: URLParser) -> None:
        with pytest.raises(InvalidURLFormatError, match="输入为空"):
            await parser.parse("   ")
        with pytest.raises(InvalidURLFormatError, match="未找到抖音链接"):
            await parser.parse("没有任何链接的普通文本")
        with pytest.raises(InvalidURLFormatError, match="无法识别"):
            await parser.parse("https://www.douyin.com/discover/123")

    def test_extract_url_and_helpers(self, parser: URLParser) -> None:
        text = "看看这个，https://v.douyin.com/AbCd123/，再看 https://www.example.com/x"
        assert parser.extract_url(text) == "https://v.douyin.com/AbCd123/"
        assert parser.extract_short_urls(text) == ["https://v.douyin.com/AbCd123/"]
        assert parser.extract_url("no url") is None
        assert parser.extract_short_urls("") == []
        url = f"https://www.douyin.com/video/{VALID_ID}"
        assert parser.identify_type(url) == "video"
        assert parser.extract_aweme_id(url) == VALID_ID
        assert parser.extract_sec_user_id(f"https://www.douyin.com/user/{SEC_UID}") == SEC_UID


class TestShortLinks:
    async def test_multi_hop_expansion(self, parser: URLParser) -> None:
        first = MagicMock(headers={"location": "https://v.douyin.com/NextHop/"})
        second = MagicMock(headers={"location": f"https://www.douyin.com/note/{VALID_ID}"})
        parser._http_client.get.side_effect = [first, second]
        parsed = await parser.parse("https://v.douyin.com/AbCd123/")
        assert parsed.type == "video"
        assert parsed.aweme_id == VALID_ID
        assert parsed.content_hint == "image_set"
        assert parser._http_client.get.await_count == 2

    async def test_evil_redirect_rejected(self, parser: URLParser) -> None:
        response = MagicMock(headers={"location": "http://169.254.169.254/latest/meta-data/"})
        parser._http_client.get.return_value = response
        with pytest.raises(InvalidURLFormatError, match="非抖音域名"):
            await parser.parse("https://v.douyin.com/AbCd123/")

    async def test_no_location_uses_response_url(self, parser: URLParser) -> None:
        response = MagicMock(headers={}, url=f"https://www.douyin.com/video/{VALID_ID}")
        parser._http_client.get.return_value = response
        parsed = await parser.parse("https://v.douyin.com/AbCd123/")
        assert parsed.aweme_id == VALID_ID

    async def test_landing_non_douyin_rejected(self, parser: URLParser) -> None:
        response = MagicMock(headers={}, url="https://evil.example.com/x")
        parser._http_client.get.return_value = response
        with pytest.raises(InvalidURLFormatError, match="非抖音域名"):
            await parser.parse("https://v.douyin.com/AbCd123/")

    async def test_too_many_redirects(self, parser: URLParser) -> None:
        response = MagicMock(headers={"location": "https://v.douyin.com/Loop/"})
        parser._http_client.get.return_value = response
        with pytest.raises(InvalidURLFormatError, match="次数过多"):
            await parser.parse("https://v.douyin.com/AbCd123/")

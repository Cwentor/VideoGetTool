"""抖音 Web API 调用规范常量与参数构造。

集中维护端点 URL、浏览器环境基础参数与各接口参数构造，供链接解析、
详情解析、主页抓取、合集抓取与 Cookie 测试复用。
"""

from __future__ import annotations

# === 接口 URL 常量 ===
AWEME_DETAIL_URL: str = "https://www.douyin.com/aweme/v1/web/aweme/detail/"
AWEME_POST_URL: str = "https://www.douyin.com/aweme/v1/web/aweme/post/"
MIX_AWEME_URL: str = "https://www.douyin.com/aweme/v1/web/mix/aweme/"
GENERAL_SEARCH_URL: str = "https://www.douyin.com/aweme/v1/web/general/search/single/"
USER_PROFILE_SELF_URL: str = "https://www.douyin.com/aweme/v1/web/user/profile/self/"

# === 浏览器环境基础参数 ===
# 与 Signer.DEFAULT_USER_AGENT 的 Chrome/130 Windows 指纹保持一致
DEFAULT_USER_AGENT: str = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Safari/537.36"
)
DEFAULT_REFERER: str = "https://www.douyin.com/"
DEFAULT_ORIGIN: str = "https://www.douyin.com"
DEFAULT_ACCEPT: str = "application/json, text/plain, */*"
DEFAULT_ACCEPT_LANGUAGE: str = "zh-CN,zh;q=0.9"
DEFAULT_SEC_CH_UA: str = '"Chromium";v="130", "Google Chrome";v="130", "Not-A.Brand";v="99"'

# 所有抖音 Web API 共用的请求参数（2026-12 对齐 v5 行为：version_code=290100）
COMMON_FIXED_PARAMS: dict[str, str] = {
    "device_platform": "webapp",
    "aid": "6383",
    "channel": "channel_pc_web",
    "pc_client_type": "1",
    "version_code": "290100",
    "version_name": "29.1.0",
    "cookie_enabled": "true",
    "screen_width": "1920",
    "screen_height": "1080",
    "browser_language": "zh-CN",
    "browser_platform": "Win32",
    "browser_name": "Chrome",
    "browser_version": "130.0.0.0",
    "browser_online": "true",
    "engine_name": "Blink",
    "engine_version": "130.0.0.0",
    "os_name": "Windows",
    "os_version": "10",
    "cpu_core_num": "12",
    "device_memory": "8",
    "platform": "PC",
    "downlink": "10",
    "effective_type": "4g",
    "round_trip_time": "0",
    "update_version_code": "170400",
}

POST_PAGE_SIZE: int = 20
MIX_PAGE_SIZE: int = 20

COOKIE_TEST_SEARCH_KEYWORD: str = "test"
COOKIE_TEST_SEARCH_COUNT: int = 10
COOKIE_TEST_SEARCH_OFFSET: int = 0


def build_detail_params(aweme_id: str) -> dict[str, str]:
    """构造作品详情接口参数。"""
    return {**COMMON_FIXED_PARAMS, "aweme_id": str(aweme_id)}


def build_post_params(
    sec_user_id: str,
    max_cursor: int | str = 0,
    count: int = POST_PAGE_SIZE,
) -> dict[str, str]:
    """构造用户主页作品列表接口参数。"""
    return {
        **COMMON_FIXED_PARAMS,
        "sec_user_id": str(sec_user_id),
        "max_cursor": str(max_cursor),
        "count": str(count),
        "publish_video_strategy_type": "2",
        "from_user_page": "1",
        "locate_query": "false",
        "need_time_list": "1",
        "show_live_replay_strategy": "1",
        "time_list_query": "0",
        "pc_libra_divert": "Windows",
        "whale_cut_token": "",
    }


def build_mix_posts_params(
    mix_id: str,
    cursor: int | str = 0,
    count: int = MIX_PAGE_SIZE,
) -> dict[str, str]:
    """构造合集作品列表接口参数。"""
    return {
        **COMMON_FIXED_PARAMS,
        "mix_id": str(mix_id),
        "cursor": str(cursor),
        "count": str(count),
    }


def build_cookie_test_params() -> dict[str, str]:
    """构造 Cookie 测试 search 接口参数。"""
    return {
        **COMMON_FIXED_PARAMS,
        "keyword": COOKIE_TEST_SEARCH_KEYWORD,
        "count": str(COOKIE_TEST_SEARCH_COUNT),
        "offset": str(COOKIE_TEST_SEARCH_OFFSET),
    }


__all__ = [
    "AWEME_DETAIL_URL",
    "AWEME_POST_URL",
    "COMMON_FIXED_PARAMS",
    "COOKIE_TEST_SEARCH_COUNT",
    "COOKIE_TEST_SEARCH_KEYWORD",
    "COOKIE_TEST_SEARCH_OFFSET",
    "DEFAULT_ACCEPT",
    "DEFAULT_ACCEPT_LANGUAGE",
    "DEFAULT_ORIGIN",
    "DEFAULT_REFERER",
    "DEFAULT_SEC_CH_UA",
    "DEFAULT_USER_AGENT",
    "GENERAL_SEARCH_URL",
    "MIX_AWEME_URL",
    "MIX_PAGE_SIZE",
    "POST_PAGE_SIZE",
    "USER_PROFILE_SELF_URL",
    "build_cookie_test_params",
    "build_detail_params",
    "build_mix_posts_params",
    "build_post_params",
]

"""抖音作品 / 合集 ID 本地校验。

抖音的 aweme_id 与 mix_id 采用 64 位 Snowflake 编码：高 32 位为生成时的
Unix 秒时间戳。这里只校验 ID 是否有机会真实存在（十进制、范围、内嵌时间
合理），不访问网络；具体作品是否存在仍由平台接口判定。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from crawlers.exceptions import InvalidAwemeIdError

#: 生成时间下限（抖音上线之后）
_MIN_MINTED_AT = datetime(2016, 1, 1, tzinfo=UTC)
#: 允许的时钟正向偏差
_MAX_FUTURE_SKEW = timedelta(minutes=10)
#: 无符号 64 位上限
_MAX_ID_VALUE = (1 << 64) - 1
#: 十进制位数上限
_MAX_DIGITS = 20
#: 时间戳所在位移
_TIMESTAMP_SHIFT = 32


def is_valid_aweme_id(value: str) -> bool:
    """判断字符串是否可能是一个合法的抖音作品 / 合集 ID。"""
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or not text.isdigit() or len(text) > _MAX_DIGITS:
        return False
    number = int(text)
    if number <= 0 or number > _MAX_ID_VALUE:
        return False
    seconds = number >> _TIMESTAMP_SHIFT
    try:
        minted_at = datetime.fromtimestamp(seconds, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return False
    now = datetime.now(UTC)
    return _MIN_MINTED_AT <= minted_at <= now + _MAX_FUTURE_SKEW


def require_aweme_id(value: str, *, field: str = "aweme_id") -> str:
    """校验并返回规范化 ID；不合法时抛出 InvalidAwemeIdError。"""
    text = (value or "").strip()
    if not is_valid_aweme_id(text):
        raise InvalidAwemeIdError(f"{field} 格式无效: {value!r}")
    return text


def is_valid_sec_user_id(value: str) -> bool:
    """判断 sec_user_id 是否具备基本可用形态。"""
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not (8 <= len(text) <= 256):
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        return False
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-=+.")
    return all(ch in allowed for ch in text)


__all__ = [
    "is_valid_aweme_id",
    "is_valid_sec_user_id",
    "require_aweme_id",
]

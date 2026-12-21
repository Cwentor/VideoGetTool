"""A-Bogus 签名（按抖音 Web 端 ``bdms.js`` 可观察输出行为独立实现）。

输入为编码后的查询参数串、请求体与 User-Agent；输出为 44 字符左右的
可逆签名串。签名内嵌查询串、请求体、UA 的 SM3 摘要片段、毫秒时钟与浏览器
环境指纹，随机噪声不进入可恢复字段。

该实现不复制参考仓库源码，只依据公开协议事实与平台输出向量校验。
"""

from __future__ import annotations

import random
import time
import urllib.parse
from collections.abc import Sequence

from crawlers.exceptions import SignError
from crawlers.signer.sm3 import sm3_array

# 两个字符表：s3 用于 UA 摘要中间编码，s4 用于最终签名编码
ALPHABET_S3 = "ckdp1h4ZKsUB80/Mfvw36XIgR25+WQAlEi7NLboqYTOPuzmFjJnryx9HVGDaStCe"
ALPHABET_S4 = "Dkdpgh2ZmsQB80/MfvV36XI1R45-WUAlEixNLwoqYTOPuzKFjJnry79HbGcaStCe"

_SALT = "dhzx"
_HEADER_MAGIC = (3, 82)
_SDK_VERSION = (1, 0, 1, 0)
_PAYLOAD_KEY = 0xD3
_FORTNIGHT_EPOCH_MS = 1_721_836_800_000
_PAGE_ID = 6241
_AID = 6383
_ENV_FLAGS = 1
_DETECT_FLAGS = 14
_NR_FLAGS = 0x21
_NR_TAG = (0, 0, 0, 0)
_TRIPWIRE_LOCKED = 3
_CALL_BUCKET = 6

DEFAULT_BROWSER_INFO = "1920|947|1920|1032|1920|1032|1920|1080|Win32"

_NOISE_MASKS = (0x91, 0x42, 0x2C)
_DATA_MASKS = (0x6E, 0xBD, 0xD3)
_TRIPWIRE_SET = 0xB2
_TRIPWIRE_FREE = 0x4D

_FIELD_ORDER: tuple[str, ...] = (
    "L34", "L44", "L56", "L61", "L73", "L29", "L70", "L45", "L35", "L49",
    "L38", "L66", "L51", "L68", "L28", "L48", "L64", "L47", "L30", "L71",
    "L26", "L55", "L31", "L69", "L59", "L40", "L62", "L63", "L27", "L72",
    "L41", "L74", "L57", "L52", "L42", "L39", "L33", "L67", "L53", "L43",
    "L65", "L46", "L36", "L24", "L60", "L32", "L79", "L80", "L84", "L85",
)  # fmt: skip

# (slots, digest indices, canary triple)
_DIGEST_CHAINS: dict[str, tuple[tuple[str, str, str], tuple[int, int], tuple[int, int, int]]] = {
    "query": (("L48", "L49", "L51"), (9, 18), (3, 11, 12)),
    "body": (("L52", "L53", "L55"), (10, 19), (4, 8, 9)),
    "user_agent": (("L56", "L57", "L59"), (11, 21), (5, 12, 13)),
}

_BROWSER_FAMILY_OFFSETS = {
    "chrome": 0,
    "firefox": 40,
    "safari": 81,
    "edge": 125,
    "huawei": 170,
    "other": 210,
}


def _js_bytes(text: str) -> bytes:
    """按 JS UTF-16 code unit 规则取字节（非 UTF-8）。"""
    units = text.encode("utf-16-le")
    out = bytearray()
    for index in range(0, len(units), 2):
        code = units[index] | (units[index + 1] << 8)
        if code & 0xFF00:
            out.append(code >> 8)
        out.append(code & 0xFF)
    return bytes(out)


def _le_bytes(value: int, count: int) -> list[int]:
    return [(value >> (8 * index)) & 0xFF for index in range(count)]


def _sdk_rc4(key: bytes, data: bytes) -> bytes:
    """与标准 RC4 不同的 S 盒初始化与密钥调度变体。"""
    box = [255 - index for index in range(256)]
    cursor = 0
    for index in range(256):
        cursor = (cursor * box[index] + cursor + key[index % len(key)]) % 256
        box[index], box[cursor] = box[cursor], box[index]
    out = bytearray(len(data))
    i = 0
    j = 0
    for position, byte in enumerate(data):
        i = (i + 1) % 256
        j = (j + box[i]) % 256
        box[i], box[j] = box[j], box[i]
        out[position] = byte ^ box[(box[i] + box[j]) % 256]
    return bytes(out)


def _b64encode(data: bytes, alphabet: str) -> str:
    table = alphabet
    out: list[str] = []
    for offset in range(0, len(data), 3):
        chunk = data[offset : offset + 3]
        value = int.from_bytes(chunk + b"\x00" * (3 - len(chunk)), "big")
        digits = [(value >> shift) & 0x3F for shift in (18, 12, 6, 0)]
        out.extend(table[digit] for digit in digits[: len(chunk) + 1])
    out.append("=" * ((4 - len(out) % 4) % 4))
    return "".join(out)


def _mask_pair(
    pair: tuple[int, int],
    rng: random.Random,
    *,
    low: int | None = None,
    high: int | None = None,
) -> list[int]:
    draw = int(rng.random() * 65535)
    low_byte = draw & 0xFF if low is None else low & 0xFF
    high_byte = (draw >> 8) & 0xFF if high is None else high & 0xFF
    return [
        (low_byte & 0xAA) | (pair[0] & 0x55),
        (low_byte & 0x55) | (pair[0] & 0xAA),
        (high_byte & 0xAA) | (pair[1] & 0x55),
        (high_byte & 0x55) | (pair[1] & 0xAA),
    ]


def _expand_noise(body: bytes, rng: random.Random) -> bytes:
    out = bytearray()
    for offset in range(0, len(body), 3):
        group = body[offset : offset + 3]
        if len(group) < 3:
            out.append(group[0])
            if len(group) > 1 and group[1]:
                out.append(group[1])
            continue
        noise = int(rng.random() * 1000) & 0xFF
        for mask, data_mask, byte in zip(_NOISE_MASKS, _DATA_MASKS, group, strict=True):
            out.append((noise & mask) | (byte & data_mask))
        out.append(
            (group[0] & _NOISE_MASKS[0])
            | (group[1] & _NOISE_MASKS[1])
            | (group[2] & _NOISE_MASKS[2])
        )
    return bytes(out)


def _browser_family(user_agent: str) -> str:
    lowered = user_agent.lower()
    if "edg" in lowered:
        return "edge"
    if "huawei" in lowered:
        return "huawei"
    if "firefox" in lowered:
        return "firefox"
    if "chrome" in lowered:
        return "chrome"
    if "safari" in lowered:
        return "safari"
    return "other"


def _header_noise(user_agent: str, rng: random.Random) -> int:
    base = _BROWSER_FAMILY_OFFSETS[_browser_family(user_agent)]
    return (base + int(rng.random() * 40)) & 0xFF


def _probe_byte(rng: random.Random) -> int:
    value = int(rng.random() * 240)
    return value + value % 2 + 1 if value > 109 else value


def _tripwire_byte(rng: random.Random) -> int:
    return (int(rng.random() * 255) & _TRIPWIRE_FREE) | _TRIPWIRE_SET


def _first_canary(digest: Sequence[int], offset: int, sentinel: int, fallback: int) -> int:
    for value in digest[offset:]:
        if value != sentinel:
            return value
    return fallback


def _digest_pair(text: str) -> list[int]:
    return sm3_array(sm3_array(text + _SALT))


def _digest_user_agent(user_agent: str, rng: random.Random) -> list[int]:
    del rng  # UA 摘要本身不带随机数，保留参数便于将来代理配置
    key = bytes((_ENV_FLAGS // 256, _ENV_FLAGS % 256, _DETECT_FLAGS % 256))
    raw = bytes(byte & 0xFF for byte in _js_bytes(user_agent.strip()))
    sealed = _sdk_rc4(key, raw)
    return sm3_array(_b64encode(sealed, ALPHABET_S3))


def _chain_values(
    chain: tuple[tuple[str, str, str], tuple[int, int], tuple[int, int, int]],
    digest: Sequence[int],
) -> tuple[int, int, int]:
    slots, indices, canary = chain
    del slots
    first, second = indices
    return digest[first], digest[second], _first_canary(digest, *canary)


def _browser_info_from_screen(width: int, height: int, platform: str) -> str:
    avail_height = max(height - 48, 1)
    inner_height = max(avail_height - 85, 1)
    return "|".join(
        str(value)
        for value in (
            width,
            inner_height,
            width,
            avail_height,
            width,
            avail_height,
            width,
            height,
            platform,
        )
    )


def browser_info_for_screen(width: int, height: int, platform: str = "Win32") -> str:
    """由屏幕尺寸生成一组自洽的浏览器窗口几何字符串。"""
    return _browser_info_from_screen(width, height, platform)


class ABogusSigner:
    """A-Bogus 签名器（兼容原 ``sign(params, user_agent)`` 接口）。"""

    def __init__(
        self,
        timestamp_ms: int | None = None,
        rng: random.Random | None = None,
        browser_info: str = DEFAULT_BROWSER_INFO,
    ) -> None:
        self._timestamp_ms = timestamp_ms
        self._rng = rng or random.Random()
        self._browser_info = browser_info

    def _build_fields(
        self,
        query: str,
        body: str,
        user_agent: str,
        now_ms: int,
    ) -> dict[str, int]:
        info_bytes = _js_bytes(self._browser_info)
        tail_bytes = _js_bytes(f"{(now_ms + 3) & 0xFF},")
        ink = now_ms - 1
        fortnights = (now_ms - _FORTNIGHT_EPOCH_MS) // (1000 * 60 * 60 * 24 * 14)
        fields: dict[str, int] = {
            "L24": 41,
            "L26": fortnights,
            "L27": _CALL_BUCKET,
            "L28": 3,
            "L35": _ENV_FLAGS & 0xFF,
            "L36": (_ENV_FLAGS // 256) & 0xFF,
            "L38": _NR_FLAGS & 0xFF,
            "L39": (_NR_FLAGS >> 8) & 0xFF,
            "L66": _TRIPWIRE_LOCKED,
            "L79": len(info_bytes) & 0xFF,
            "L80": (len(info_bytes) >> 8) & 0xFF,
            "L84": len(tail_bytes) & 0xFF,
            "L85": (len(tail_bytes) >> 8) & 0xFF,
        }
        for index, byte in enumerate(_le_bytes(now_ms, 6)):
            fields[f"L{29 + index}"] = byte
        for index, byte in enumerate(_le_bytes(_DETECT_FLAGS, 4)):
            fields[f"L{44 + index}"] = byte
        for index, byte in enumerate(_NR_TAG):
            fields[f"L{40 + index}"] = byte
        for index, byte in enumerate(_le_bytes(ink, 6)):
            fields[f"L{60 + index}"] = byte
        for index, byte in enumerate(_le_bytes(_PAGE_ID, 4)):
            fields[f"L{67 + index}"] = byte
        for index, byte in enumerate(_le_bytes(_AID, 4)):
            fields[f"L{71 + index}"] = byte
        digests = {
            "query": _digest_pair(query),
            "body": _digest_pair(body),
            "user_agent": _digest_user_agent(user_agent, self._rng),
        }
        for name, chain in _DIGEST_CHAINS.items():
            values = _chain_values(chain, digests[name])
            for slot, value in zip(chain[0], values, strict=True):
                fields[slot] = value
        return fields

    def get_value(
        self,
        query: str,
        user_agent: str,
        *,
        body: str = "",
        content_type: str = "",
        now_ms: int | None = None,
    ) -> str:
        """计算 a_bogus 值。"""
        if not user_agent or not isinstance(user_agent, str):
            raise SignError("User-Agent 不能为空", algorithm="abogus")
        if "multipart/form-data" in content_type.lower():
            body = ""
        clock = now_ms if now_ms is not None else self._timestamp_ms
        if clock is None:
            clock = int(time.time() * 1000)
        if clock < _FORTNIGHT_EPOCH_MS:
            raise SignError("A_Bogus 时间戳早于算法纪元", algorithm="abogus")
        try:
            fields = self._build_fields(query, body, user_agent, clock)
            version = _mask_pair(_SDK_VERSION[:2], self._rng) + _mask_pair(
                _SDK_VERSION[2:],
                self._rng,
                low=_probe_byte(self._rng),
                high=_tripwire_byte(self._rng),
            )
            checksum = 0
            for byte in version:
                checksum ^= byte
            for name in _FIELD_ORDER:
                checksum ^= fields[name]
            payload = bytes(fields[name] for name in _FIELD_ORDER)
            payload += _js_bytes(self._browser_info)
            payload += _js_bytes(f"{(clock + 3) & 0xFF},")
            payload += bytes((checksum,))
            header = bytes(
                _mask_pair(
                    _HEADER_MAGIC,
                    self._rng,
                    high=_header_noise(user_agent, self._rng),
                )
            )
            frame = _expand_noise(payload, self._rng)
            sealed = _sdk_rc4(bytes((_PAYLOAD_KEY,)), bytes(version) + frame)
            return _b64encode(header + sealed, ALPHABET_S4)
        except SignError:
            raise
        except Exception as exc:
            raise SignError(f"A_Bogus 签名计算失败: {exc}", algorithm="abogus") from exc

    def sign(
        self,
        params: dict,
        user_agent: str,
        *,
        body: str = "",
        content_type: str = "",
    ) -> str:
        """兼容旧接口：由参数字典序列化查询串并生成 a_bogus。"""
        if not params or not isinstance(params, dict):
            raise SignError("参数字典不能为空", algorithm="abogus")
        query = urllib.parse.urlencode(params)
        return self.get_value(
            query,
            user_agent,
            body=body,
            content_type=content_type,
        )


__all__ = [
    "ABogusSigner",
    "ALPHABET_S3",
    "ALPHABET_S4",
    "DEFAULT_BROWSER_INFO",
    "browser_info_for_screen",
]

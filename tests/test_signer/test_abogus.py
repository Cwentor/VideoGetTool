"""A-Bogus 签名实现测试：平台浏览器向量校验 + 结构自检 + 异常边界。"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from crawlers.exceptions import SignError
from crawlers.signer.abogus import (
    ALPHABET_S3,
    ALPHABET_S4,
    DEFAULT_BROWSER_INFO,
    ABogusSigner,
)

pytestmark = pytest.mark.signer

_FIXTURE = Path(__file__).resolve().parents[1] / "data" / "abogus_browser_vectors.json"
_SAMPLES = json.loads(_FIXTURE.read_text(encoding="utf-8"))["samples"]

_HEADER_MAGIC = (3, 82)
_SDK_VERSION = (1, 0, 1, 0)
_FORTNIGHT_EPOCH_MS = 1_721_836_800_000
_NOISE_MASKS = (0x91, 0x42, 0x2C)
_DATA_MASKS = (0x6E, 0xBD, 0xD3)
_FIELD_ORDER = (
    "L34", "L44", "L56", "L61", "L73", "L29", "L70", "L45", "L35", "L49",
    "L38", "L66", "L51", "L68", "L28", "L48", "L64", "L47", "L30", "L71",
    "L26", "L55", "L31", "L69", "L59", "L40", "L62", "L63", "L27", "L72",
    "L41", "L74", "L57", "L52", "L42", "L39", "L33", "L67", "L53", "L43",
    "L65", "L46", "L36", "L24", "L60", "L32", "L79", "L80", "L84", "L85",
)  # fmt: skip


def _decode_b64(text: str, alphabet: str) -> bytes:
    table = {ch: idx for idx, ch in enumerate(alphabet)}
    body = text.rstrip("=")
    out = bytearray()
    for offset in range(0, len(body), 4):
        chunk = body[offset : offset + 4]
        block = 0
        for ch in chunk:
            block = (block << 6) | table[ch]
        block <<= 6 * (4 - len(chunk))
        out.extend((block >> shift) & 0xFF for shift in (16, 8, 0)[: len(chunk) - 1])
    return bytes(out)


def _rc4(key: bytes, data: bytes) -> bytes:
    box = [255 - i for i in range(256)]
    cursor = 0
    for i in range(256):
        cursor = (cursor * box[i] + cursor + key[i % len(key)]) % 256
        box[i], box[cursor] = box[cursor], box[i]
    out = bytearray(len(data))
    i = j = 0
    for pos, byte in enumerate(data):
        i = (i + 1) % 256
        j = (j + box[i]) % 256
        box[i], box[j] = box[j], box[i]
        out[pos] = byte ^ box[(box[i] + box[j]) % 256]
    return bytes(out)


def _unmask_pair(carrier: bytes) -> tuple[int, int]:
    return (
        (carrier[0] & 0x55) | (carrier[1] & 0xAA),
        (carrier[2] & 0x55) | (carrier[3] & 0xAA),
    )


def _collapse_noise(frame: bytes) -> bytes:
    out = bytearray()
    for offset in range(0, len(frame), 4):
        group = frame[offset : offset + 4]
        if len(group) < 4:
            out.extend(group)
            continue
        out.extend(
            (group[idx] & data) | (group[3] & mask)
            for idx, (mask, data) in enumerate(zip(_NOISE_MASKS, _DATA_MASKS, strict=True))
        )
    return bytes(out)


def _js_bytes(text: str) -> bytes:
    units = text.encode("utf-16-le")
    out = bytearray()
    for idx in range(0, len(units), 2):
        code = units[idx] | (units[idx + 1] << 8)
        if code & 0xFF00:
            out.append(code >> 8)
        out.append(code & 0xFF)
    return bytes(out)


def _decode_signature(value: str) -> dict:
    raw = _decode_b64(value, ALPHABET_S4)
    header = _unmask_pair(raw[:4])
    plain = _rc4(bytes((0xD3,)), raw[4:])
    version_block = plain[:8]
    frame = plain[8:]
    body = _collapse_noise(frame)
    fields = {name: body[idx] for idx, name in enumerate(_FIELD_ORDER)}
    checksum = body[-1]
    checksum_calc = 0
    for byte in version_block:
        checksum_calc ^= byte
    for name in _FIELD_ORDER:
        checksum_calc ^= fields[name]
    info_len = fields["L79"] | (fields["L80"] << 8)
    tail_len = fields["L84"] | (fields["L85"] << 8)
    geometry_start = len(_FIELD_ORDER)
    geometry = body[geometry_start : geometry_start + info_len].decode("utf-8", "replace")
    tail_start = geometry_start + info_len
    tail = body[tail_start : tail_start + tail_len]
    return {
        "header": header,
        "fields": fields,
        "checksum_ok": checksum == checksum_calc,
        "geometry": geometry,
        "tail": tail,
    }


@pytest.mark.parametrize("index", range(len(_SAMPLES)))
def test_browser_vector_decodes_with_same_fields(index: int) -> None:
    """平台 bdms.js 真实样本可还原出一致结构，而非仅自洽。"""
    sample = _SAMPLES[index]
    decoded = _decode_signature(sample["a_bogus"])
    assert decoded["header"] == _HEADER_MAGIC
    assert decoded["checksum_ok"] is True
    assert decoded["geometry"] == sample["browser_info"]
    assert decoded["fields"]["L67"] == 0x61 and decoded["fields"]["L68"] == 0x18
    assert decoded["fields"]["L69"] == 0 and decoded["fields"]["L70"] == 0
    assert decoded["fields"]["L71"] == 0xEF and decoded["fields"]["L72"] == 0x18
    assert decoded["fields"]["L73"] == 0 and decoded["fields"]["L74"] == 0

    now_ms = int.from_bytes(bytes(decoded["fields"][f"L{29 + i}"] for i in range(6)), "little")
    ours = ABogusSigner(
        timestamp_ms=now_ms,
        rng=random.Random(index),
        browser_info=sample["browser_info"],
    ).get_value(sample["query"], sample["user_agent"], body=sample["body"])
    ours_decoded = _decode_signature(ours)
    assert ours_decoded["checksum_ok"] is True
    assert ours_decoded["fields"] == decoded["fields"]
    assert ours_decoded["geometry"] == decoded["geometry"]
    assert ours_decoded["tail"] == decoded["tail"]


def test_same_seed_and_clock_reproduces_byte_for_byte() -> None:
    """同一随机种子 + 时钟：输出逐字节一致，便于测试与排障。"""
    signer_a = ABogusSigner(timestamp_ms=1789010742989, rng=random.Random(7))
    signer_b = ABogusSigner(timestamp_ms=1789010742989, rng=random.Random(7))
    value_a = signer_a.get_value("aid=6383&aweme_id=123", "Mozilla/5.0 Chrome/130.0.0.0")
    value_b = signer_b.get_value("aid=6383&aweme_id=123", "Mozilla/5.0 Chrome/130.0.0.0")
    assert value_a == value_b
    assert set(value_a) <= set(ALPHABET_S4 + "=")
    decoded = _decode_signature(value_a)
    assert decoded["checksum_ok"] is True
    assert decoded["geometry"] == DEFAULT_BROWSER_INFO
    now_ms = int.from_bytes(bytes(decoded["fields"][f"L{29 + i}"] for i in range(6)), "little")
    assert now_ms == 1789010742989


def test_different_noise_changes_bytes_not_fields() -> None:
    """随机噪声只改变密文，不改变可恢复字段。"""
    first = _decode_signature(
        ABogusSigner(timestamp_ms=1789010742989, rng=random.Random(1)).get_value(
            "aid=6383", "Mozilla/5.0 Chrome/130.0.0.0"
        )
    )
    second = _decode_signature(
        ABogusSigner(timestamp_ms=1789010742989, rng=random.Random(2)).get_value(
            "aid=6383", "Mozilla/5.0 Chrome/130.0.0.0"
        )
    )
    assert first["fields"] == second["fields"]
    assert first["geometry"] == second["geometry"]


def test_content_type_multipart_blanks_body() -> None:
    signer = ABogusSigner(timestamp_ms=1789010742989, rng=random.Random(3))
    first = signer.get_value(
        "aid=6383",
        "Mozilla/5.0 Chrome/130.0.0.0",
        body="x=1",
        content_type="multipart/form-data; boundary=x",
    )
    second = ABogusSigner(timestamp_ms=1789010742989, rng=random.Random(3)).get_value(
        "aid=6383", "Mozilla/5.0 Chrome/130.0.0.0", body="", content_type="text/plain"
    )
    assert first == second


class TestABogusErrors:
    def test_empty_params_raises(self) -> None:
        with pytest.raises(SignError) as exc_info:
            ABogusSigner().sign({}, "Mozilla/5.0")
        assert exc_info.value.algorithm == "abogus"

    def test_empty_ua_raises(self) -> None:
        with pytest.raises(SignError) as exc_info:
            ABogusSigner().sign({"aid": "6383"}, "")
        assert exc_info.value.algorithm == "abogus"

    def test_clock_before_epoch_raises(self) -> None:
        with pytest.raises(SignError):
            ABogusSigner(timestamp_ms=1).get_value("aid=6383", "Mozilla/5.0")

    def test_none_params_raises(self) -> None:
        with pytest.raises(SignError):
            ABogusSigner().sign(None, "Mozilla/5.0")  # type: ignore[arg-type]


def test_alphabet_sizes() -> None:
    assert len(ALPHABET_S3) == 64
    assert len(ALPHABET_S4) == 64
    assert set(ALPHABET_S3) != set(ALPHABET_S4)

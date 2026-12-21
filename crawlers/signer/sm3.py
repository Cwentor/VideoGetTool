"""SM3 摘要（GB/T 32905-2016）纯 Python 实现，供 A-Bogus 签名使用。"""

from __future__ import annotations

import struct
from operator import xor

_MASK32 = 0xFFFFFFFF
_IV = (
    0x7380166F,
    0x4914B2B9,
    0x172442D7,
    0xDA8A0600,
    0xA96F30BC,
    0x163138AA,
    0xE38DEE4D,
    0xB0FB0E4E,
)


def _rotl32(value: int, shift: int) -> int:
    shift %= 32
    return ((value << shift) & _MASK32) | (value >> (32 - shift))


def _boolean_ff(round_index: int, x: int, y: int, z: int) -> int:
    if round_index < 16:
        return x ^ y ^ z
    return (x & y) | (x & z) | (y & z)


def _boolean_gg(round_index: int, x: int, y: int, z: int) -> int:
    if round_index < 16:
        return x ^ y ^ z
    return (x & y) | ((~x & _MASK32) & z)


def _extend_message(block: bytes) -> tuple[list[int], list[int]]:
    words = [*struct.unpack(">16I", block), *([0] * 52)]
    for index in range(16, 68):
        w3 = words[index - 3]
        w13 = words[index - 13]
        rotated_w3 = ((w3 << 15) | (w3 >> 17)) & _MASK32
        mixed = words[index - 16] ^ words[index - 9] ^ rotated_w3
        p1 = mixed ^ (mixed << 15) ^ (mixed >> 17) ^ (mixed << 23) ^ (mixed >> 9)
        words[index] = (p1 ^ (w13 << 7) ^ (w13 >> 25) ^ words[index - 6]) & _MASK32
    derived = [xor(words[index], words[index + 4]) for index in range(64)]
    return words, derived


def _compress(state: tuple[int, ...], block: bytes) -> tuple[int, ...]:
    words, derived = _extend_message(block)
    a, b, c, d, e, f, g, h = state
    for index in range(64):
        constant = 0x79CC4519 if index < 16 else 0x7A879D8A
        ss1 = _rotl32((_rotl32(a, 12) + e + _rotl32(constant, index)) & _MASK32, 7)
        ss2 = ss1 ^ _rotl32(a, 12)
        tt1 = (_boolean_ff(index, a, b, c) + d + ss2 + derived[index]) & _MASK32
        tt2 = (_boolean_gg(index, e, f, g) + h + ss1 + words[index]) & _MASK32
        d = c
        c = _rotl32(b, 9)
        b = a
        a = tt1
        h = g
        g = _rotl32(f, 19)
        f = e
        e = (tt2 ^ _rotl32(tt2, 9) ^ _rotl32(tt2, 17)) & _MASK32
    return tuple(left ^ right for left, right in zip(state, (a, b, c, d, e, f, g, h), strict=True))


def _pad_message(message: bytes) -> bytes:
    bit_length = len(message) * 8
    padded = message + b"\x80"
    padded += b"\x00" * ((56 - len(padded) % 64) % 64)
    return padded + bit_length.to_bytes(8, "big")


def sm3_digest(message: bytes) -> bytes:
    """返回 32 字节 SM3 摘要。"""
    state = _IV
    padded = _pad_message(message)
    for offset in range(0, len(padded), 64):
        state = _compress(state, padded[offset : offset + 64])
    return b"".join(word.to_bytes(4, "big") for word in state)


def sm3_array(data: str | bytes | list[int]) -> list[int]:
    """SM3 摘要转为 32 个 0..255 整数列表。"""
    if isinstance(data, str):
        raw = data.encode("utf-8")
    elif isinstance(data, bytes):
        raw = data
    else:
        raw = bytes(data)
    return list(sm3_digest(raw))


__all__ = ["sm3_array", "sm3_digest"]

"""签名结果数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SignedRequest:
    """一次请求的签名结果。

    Attributes:
        query: 完整查询串（包含业务参数、a_bogus、msToken、访客参数与网页签名），
            发送时应按此字符串原样拼接到 URL。
        params: 本次签名追加的参数（含 msToken / a_bogus / verifyFp 等），便于测试与日志。
        headers: 签名配套请求头（uifid / x-secsdk-web-signature / x-secsdk-web-expire）。
        signer: 签名器来源，``native`` 或 ``browser``。
        algorithm: 主签名算法名。
    """

    query: str
    params: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    signer: str = "native"
    algorithm: str = "a_bogus"


__all__ = ["SignedRequest"]

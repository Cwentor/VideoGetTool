"""签名算法聚合入口。

组合 A-Bogus、msToken、verifyFp 生成与网页访客签名，对外暴露稳定的
``Signer.sign(...) -> SignedRequest`` 接口。签名计算为纯 Python，无网络依赖；
浏览器回退由 HttpClient 在签名被拒绝时懒加载调用。
"""

from __future__ import annotations

import urllib.parse

from crawlers.api_spec import DEFAULT_USER_AGENT
from crawlers.exceptions import SignError
from crawlers.signer import websign
from crawlers.signer.abogus import ABogusSigner
from crawlers.signer.models import SignedRequest
from crawlers.signer.mstoken import MsTokenGenerator
from crawlers.signer.verify_fp import VerifyFpGenerator
from crawlers.signer.xbogus import XBogusSigner

__all__ = [
    "DEFAULT_USER_AGENT",
    "Signer",
    "SignedRequest",
    "XBogusSigner",
    "ABogusSigner",
    "MsTokenGenerator",
    "VerifyFpGenerator",
]


class Signer:
    """抖音 Web 请求签名器。"""

    DEFAULT_USER_AGENT: str = DEFAULT_USER_AGENT

    def __init__(self, user_agent: str | None = None) -> None:
        self._user_agent = user_agent if user_agent is not None else DEFAULT_USER_AGENT
        self._xbogus_signer = XBogusSigner()
        self._abogus_signer = ABogusSigner()
        self._mstoken_generator = MsTokenGenerator()
        self._verify_fp_generator = VerifyFpGenerator()

    def sign(
        self,
        url: str,
        params: dict,
        user_agent: str | None = None,
        cookie: str | None = None,
    ) -> SignedRequest:
        """生成带签名的完整查询串与请求头。

        查询参数顺序对齐抖音网页端：业务参数 → msToken → a_bogus →
        verifyFp/fp（来自 ``s_v_web_id`` Cookie）→ uifid → timestamp →
        x-secsdk-web-signature。
        """
        del url  # A-Bogus 只覆盖查询串与请求体，不绑定 URL 路径
        try:
            if params is None or not isinstance(params, dict):
                raise SignError("参数字典无效", algorithm=None)
            ua = user_agent if user_agent is not None else self._user_agent
            if not ua:
                raise SignError("User-Agent 不能为空", algorithm=None)

            jar = websign.parse_cookie_string(cookie) if cookie else {}
            query_params: dict[str, str] = {str(k): str(v) for k, v in params.items()}
            added: dict[str, str] = {}

            if "msToken" not in query_params:
                token = jar.get("msToken") or self._mstoken_generator.generate()
                if not token:
                    raise SignError("msToken 生成失败", algorithm="mstoken")
                query_params["msToken"] = token
                added["msToken"] = token

            encoded = urllib.parse.urlencode(query_params)
            a_bogus = self._abogus_signer.get_value(encoded, ua)
            added["a_bogus"] = a_bogus
            signed_query = f"{encoded}&a_bogus={urllib.parse.quote(a_bogus, safe='')}"

            signed_query, visitor_added, headers = websign.add_visitor_signature(signed_query, jar)
            added.update(visitor_added)
            return SignedRequest(
                query=signed_query,
                params=added,
                headers=headers,
                signer="native",
                algorithm="a_bogus",
            )
        except SignError:
            raise
        except Exception as exc:
            raise SignError(f"签名生成失败: {exc}") from exc

    def generate_ms_token(self) -> str:
        return self._mstoken_generator.generate()

    def generate_verify_fp(self) -> str:
        return self._verify_fp_generator.generate()

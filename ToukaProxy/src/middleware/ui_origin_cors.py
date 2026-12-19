"""只對 Touka 自己的網頁放行的 CORS（ADR-0337）.

判斷全交給 ``src.utils.ui_origin.is_ui_origin``（和 csrf_guard 同一份名單）。父類一律收到
``allow_origins=()``、``allow_origin_regex=None``：Starlette 的「``*`` 全開」永遠不會打開；
Starlette 以後改版不再呼叫 ``is_allowed_origin`` 時，會變成全擋，不會全開。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.utils.ui_origin import is_ui_origin
from starlette.middleware.cors import CORSMiddleware

if TYPE_CHECKING:
    from starlette.types import ASGIApp


class UiOriginCORSMiddleware(CORSMiddleware):
    """預檢與一般回應都走 ``is_allowed_origin``（Starlette ``cors.py`` 的兩處呼叫）."""

    def __init__(self, app: ASGIApp, **kwargs: Any) -> None:
        """名單不從參數來：傳進來的 ``allow_origins``／``allow_origin_regex`` 一律換成空的."""
        kwargs["allow_origins"] = ()
        kwargs["allow_origin_regex"] = None
        super().__init__(app, **kwargs)

    def is_allowed_origin(self, origin: str) -> bool:
        """同一份 Touka 網頁名單；每次請求才讀，名單換了（測試 patch）立即生效."""
        return is_ui_origin(origin)

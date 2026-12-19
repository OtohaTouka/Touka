"""CSRF Origin Guard (M1 fix).

Provides a FastAPI dependency that validates the HTTP Origin header on
state-changing requests. If the Origin is present and not a Touka web page,
the request is rejected as a potential cross-site request forgery.

Trusted origins come from ``src.utils.ui_origin`` — the same list the CORS
layer uses (ADR-0337): local or private-network hosts on the Touka web port
(``CHAT_PORT``, default 3001), plus an explicitly set ``UI_DEFAULT_URL`` and
the origins listed in ``ALLOWED_ORIGINS``.

Browser security: non-browser callers (curl, API clients) do not send the
Origin header and are therefore not affected by ``verify_origin``. Browsers
always send Origin on POST (including no-cors, forms and sendBeacon).
"""

from __future__ import annotations

import logging
from typing import Any

from src.core.exceptions import ErrorCode, ToukaException
from src.utils.ui_origin import is_ui_origin

logger = logging.getLogger(__name__)


def _request_origin(request: Any) -> str | None:
    """Origin header of a real Request or a test double (dict-like headers)."""
    try:
        return request.headers.get("origin") or request.headers.get("Origin")
    except Exception:
        return None


def verify_origin(request: Any) -> None:
    """Validate the HTTP Origin header to prevent CSRF attacks.

    Args:
        request: The incoming FastAPI Request object.

    Raises:
        ToukaException(AUTH_PERMISSION_DENIED): When the Origin header is
            present and is not a Touka web page.
    """
    origin = _request_origin(request)
    if not origin:
        # No Origin header — direct API call (not from a browser cross-origin request)
        return

    if not is_ui_origin(origin):
        logger.warning("🚫 [CSRF] Blocked request from untrusted origin: %s", origin)
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)


def require_trusted_origin(request: Any) -> None:
    """比 ``verify_origin`` 嚴：一定要帶 Origin，而且是 Touka 自己的網頁（ADR-0320、ADR-0337）。

    給從設定頁發動、會讓本機小幫手跳視窗的端點，以及舊的 ``/terminal/approve|reject``
    （2026-11-24）用。不是瀏覽器的程式可以自己帶 Origin，
    所以這只是多一層防護；真正的關卡是人類管理員身分加上比對配對的人。
    """
    origin = _request_origin(request)
    if not origin or not is_ui_origin(origin):
        logger.warning("🚫 [CSRF] Missing or untrusted origin on a strict endpoint: %s", origin)
        raise ToukaException(ErrorCode.AUTH_PERMISSION_DENIED)

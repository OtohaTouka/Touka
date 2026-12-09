"""埠號解析（ADR-0337）：隔離層擋埠與 Touka 網頁來源名單共用；壞值一律回 None."""

from __future__ import annotations

from urllib.parse import urlsplit

from src.sandbox_kernel.spec import MAX_PORT

MIN_PORT = 1
# scheme → 網址或 Origin 沒寫埠時的預設埠（Touka 網頁來源名單與通行密鑰來源共用）
WEB_SCHEMES: dict[str, int] = {"http": 80, "https": 443}


def parse_port(value: object) -> int | None:
    """設定值轉成埠號；不是 ``MIN_PORT``～``MAX_PORT`` 的整數回 None.

    沿用 ``int(str(value).strip())``：前後空白、``+3001``、``3_001`` 的結果和隔離層原本相同；
    先轉成字串，所以 ``True`` 是 ``"True"``，不會被當成 1。
    """
    try:
        port = int(str(value).strip())
    except ValueError:
        return None
    return port if MIN_PORT <= port <= MAX_PORT else None


def url_port(url: str | None) -> int | None:
    """網址裡明寫的埠；沒寫、寫壞或超出範圍回 None.

    不補 scheme 的預設埠：隔離層拿它擋 Touka 自己的埠，補了會擋到 80／443（代理人的 HTTPS 全斷）。
    """
    try:
        port = urlsplit(url or "").port
    except ValueError:
        return None
    return port if port is not None and MIN_PORT <= port <= MAX_PORT else None

"""打招呼只回應本機的 Host（協議第 5 版，禁令 18：跨切面安全邏輯抽成純函式）.

小幫手連 ``127.0.0.1``，送的 Host 一定是本機。網頁用 DNS 重新綁定連到本機時，瀏覽器送的 Host
是它自己的網域，這裡就不回章。容器裡的程式可以假造 Host，這一層擋不住它，也不是為它設的。
"""

from __future__ import annotations

import re
from typing import Final

_LOOPBACK_NAMES: Final = frozenset({"127.0.0.1", "localhost", "[::1]"})
_HOST: Final = re.compile(r"(?P<name>\[::1\]|[A-Za-z0-9.-]+)(?::(?P<port>[0-9]{1,5}))?")


def is_loopback_host(host: str | None) -> bool:
    """Host 標頭是不是本機（不分大小寫、埠不限）。格式不對一律不是。"""
    if not host:
        return False
    match = _HOST.fullmatch(host)
    return match is not None and match.group("name").lower() in _LOOPBACK_NAMES

"""這個請求從哪裡來（登入、註冊的次數照它算；純函式，ADR-0380）。"""

from __future__ import annotations

import ipaddress

UNKNOWN_SOURCE = "unknown"
IPV6_SOURCE_PREFIX = 64  # 一般一戶拿到整段 /64，換後半段不算換來源


def _address(text: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        found = ipaddress.ip_address((text or "").strip())
    except ValueError:
        return None
    return getattr(found, "ipv4_mapped", None) or found


def client_source(
    peer: str | None, real_ip: str | None, forwarded_for: str | None, *, cloud_mode: bool
) -> str:
    """回計次用的來源；不是位址的一律同一格（``unknown``），不能當成新的來源.

    ``CLOUD_MODE`` 開著、直接連線的是私網或本機（前面有反向代理）時，才看代理寫的標頭：
    ``X-Real-IP`` 要和 ``X-Forwarded-For`` 最後一個（離我們最近的代理寫的）是同一個位址，
    對不上就用連線位址。官方的 nginx 範本兩個都寫、一定對得上。
    """
    source = _address(peer)
    if cloud_mode and source is not None and (source.is_private or source.is_loopback):
        told = _address(real_ip)
        if told is not None and told == _address((forwarded_for or "").rpartition(",")[2]):
            source = told
    if source is None:
        return UNKNOWN_SOURCE
    if source.version == 6:
        return str(ipaddress.IPv6Network((int(source), IPV6_SOURCE_PREFIX), strict=False))
    return str(source)

"""抓外面的網頁之前檢查網址與位址（ADR-0363 PR 5；純函式）：只准公網的 http、https.

和 ``ssrf_guard`` 相反：那邊是管理員設定的連線，刻意放行自架與區網；這裡的網址來自模型，內網
一律不准。
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import idna

MAX_URL_CHARS = 2_000
MAX_HOST_CHARS = 253
_PORTS = {"http": 80, "https": 443}
_SAFE = "%/:@!$&'()*+,;=~-._?"
_ASCII_NAME = re.compile(r"[a-z0-9_-]{1,63}(\.[a-z0-9_-]{1,63})+")  # 實際的網域有底線、連著的連字號
# Azure 的內部服務位址：看起來是公網，其實只有虛擬機自己連得到
_NOT_PUBLIC = frozenset({ipaddress.ip_address("168.63.129.16")})
# IPv6 只准一般的公網位址；這幾段裡面包著 IPv4 或另有用途
_V6_PUBLIC = ipaddress.ip_network("2000::/3")
_V6_WRAPPED = tuple(ipaddress.ip_network(n) for n in ("2001::/23", "2002::/16"))


@dataclass(frozen=True)
class PublicUrl:
    """檢查過寫法的網址；``host`` 是小寫的 ASCII，位址還沒查."""

    scheme: str
    host: str
    target: str

    @property
    def port(self) -> int:
        """只有預設埠."""
        return _PORTS[self.scheme]

    @property
    def text(self) -> str:
        """比對用的固定寫法：沒有片段、沒有預設埠."""
        return f"{self.scheme}://{self.host}{self.target}"


def parse_public_url(url: object) -> PublicUrl | None:
    """寫法可以抓就回固定寫法；帶帳密、別的埠、別的協定、空白或控制字元都回 None."""
    if not isinstance(url, str) or len(url) > MAX_URL_CHARS:
        return None
    text = url.strip()
    if "\\" in text or any(char.isspace() or not char.isprintable() for char in text):
        return None
    try:
        parts = urlsplit(text)
        port, host = parts.port, (parts.hostname or "").rstrip(".")
        scheme = parts.scheme.lower()
        if scheme not in _PORTS or "@" in parts.netloc or port not in (None, _PORTS[scheme]):
            return None
        if "%" in host:  # IPv6 的介面編號，或跳脫過的網域
            return None
        host = f"[{ipaddress.IPv6Address(host)}]" if ":" in host else _ascii_host(host)
    except ValueError:  # idna.IDNAError 也是
        return None
    target = quote(parts.path or "/", safe=_SAFE)
    if parts.query:
        target += "?" + quote(parts.query, safe=_SAFE)
    return PublicUrl(scheme, host, target)


def _ascii_host(host: str) -> str:
    """網域要有點、最後一段不能全是數字：舊式 IPv4 寫法（整數、十六進位、少幾段）都不算網域."""
    name = host if host.isascii() else idna.encode(host, uts46=True).decode("ascii")
    last = name.rpartition(".")[2]
    if _ASCII_NAME.fullmatch(name) is None or len(name) > MAX_HOST_CHARS:
        raise ValueError
    if last.isdigit() or last.startswith("0x"):
        return str(ipaddress.IPv4Address(name))
    return name


def is_public(address: str) -> bool:
    """DNS 查到的位址是不是公網；``is_global`` 單獨不夠（多播、包著內網 IPv4 的 IPv6 也回 True）."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if ip.version == 6:
        return ip in _V6_PUBLIC and ip.is_global and not any(ip in net for net in _V6_WRAPPED)
    return ip.is_global and not ip.is_multicast and not ip.is_reserved and ip not in _NOT_PUBLIC


_SECOND_LEVEL = frozenset(
    {"com", "net", "org", "gov", "edu", "ac", "co", "ne", "or", "go", "idv"}
)


def site_of(host: str) -> str:
    """算次數用的網站：子網域算同一個；``com.tw``、``co.uk`` 這類多留一段."""
    parts = host.split(".")
    if host.startswith("[") or parts[-1].isdigit():
        return host
    country = len(parts[-1]) == 2 and len(parts) > 2 and parts[-2] in _SECOND_LEVEL
    return ".".join(parts[-3 if country else -2 :])

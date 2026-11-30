"""Touka 網頁來源名單（ADR-0337）：瀏覽器放行（CORS）與來源檢查（csrf_guard）共用的唯一判斷.

只信任 Touka 自己的網頁：

- 本機名字（``localhost``、``127.0.0.1``、``[::1]``）或私網 IP（10/8、172.16/12、192.168/16），
  而且埠是 Touka 網頁的埠：``CHAT_PORT``，沒設就是 ``DEFAULT_UI_PORT``；
- 明確設定的 ``UI_DEFAULT_URL`` 與 ``ALLOWED_ORIGINS`` 列的網址（正規化後完全相同）。

其他一律不信任（預設拒絕），包括 ``null``、``vscode-webview://``、公開網域與其他埠。
cookie 不分埠：其他埠的網頁仍能塞滿 cookie 把 Touka 的擠掉，這裡擋不到（ADR-0337「修不到的」）。
"""

from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from src.config import settings
from src.utils.ports import MAX_PORT, MIN_PORT, parse_port

if TYPE_CHECKING:
    from src.config import Settings

logger = logging.getLogger(__name__)

DEFAULT_UI_PORT = 3001
# scheme → Origin 沒寫埠時的預設埠
WEB_SCHEMES: dict[str, int] = {"http": 80, "https": 443}
# urlsplit 的 hostname 已轉小寫、IPv6 去掉方括號；範圍和 ADR-0118 的舊正規式相同（只有 127.0.0.1）
LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})
PRIVATE_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
# 各來源容許的路徑：瀏覽器的 Origin 標頭沒有路徑；ALLOWED_ORIGINS 容許結尾的 /；
# UI_DEFAULT_URL 只取來源部分（傳 None，路徑與查詢都不看）
HEADER_PATHS = frozenset({""})
LISTED_PATHS = frozenset({"", "/"})

OriginKey = tuple[str, str, int]  # (scheme, host, port)


@dataclass(frozen=True)
class UiOriginPolicy:
    """一份網頁來源名單：明列網址、網頁埠，以及建立時被丟掉的設定名稱（給啟動記錄，不含設定值）."""

    origins: frozenset[OriginKey]
    ports: frozenset[int]
    dropped: tuple[str, ...] = ()


def _origin_key(value: str, allowed_paths: frozenset[str] | None) -> OriginKey | None:
    """``scheme://host[:port]`` 拆成 (scheme, host, port)；形狀不對回 None.

    主機名稱含 ``*`` 也回 None：名單不支援萬用字元，寫了要在啟動記錄看得到，不能默默比對不到。
    """
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = parts.hostname
    if scheme not in WEB_SCHEMES or not host or "*" in host:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if allowed_paths is not None and (
        parts.path not in allowed_paths or parts.query or parts.fragment
    ):
        return None
    if port is None:
        port = WEB_SCHEMES[scheme]
    if not MIN_PORT <= port <= MAX_PORT:
        return None
    return scheme, host, port


def _is_local_host(host: str) -> bool:
    """本機名字或私網 IPv4."""
    if host in LOOPBACK_NAMES:
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.version == 4 and any(address in network for network in PRIVATE_NETWORKS)


def build_ui_origin_policy(
    chat_port: str, ui_default_url: str | None, allowed_origins: str
) -> UiOriginPolicy:
    """從設定建名單（純函式）；``ui_default_url`` 傳明確設定的值或 None.

    網頁埠：``CHAT_PORT`` 有效就只有它，否則是 ``DEFAULT_UI_PORT``。設了 ``CHAT_PORT`` 就不再信任
    3001：別的開發伺服器在 3000 被占時常自動跳到 3001。空白當作沒設；寫壞的設定丟掉並記名稱。
    """
    dropped: list[str] = []
    port = DEFAULT_UI_PORT
    if chat_port.strip():
        parsed = parse_port(chat_port)
        if parsed is None:
            dropped.append("CHAT_PORT")
        else:
            port = parsed
    origins: set[OriginKey] = set()
    for index, entry in enumerate(e.strip() for e in allowed_origins.split(",")):
        if not entry:
            continue
        key = _origin_key(entry, LISTED_PATHS)
        if key is None:
            dropped.append(f"ALLOWED_ORIGINS entry #{index + 1}")
        else:
            origins.add(key)
    if ui_default_url and ui_default_url.strip():
        key = _origin_key(ui_default_url.strip(), None)
        if key is None:
            dropped.append("UI_DEFAULT_URL")
        else:
            origins.add(key)
    return UiOriginPolicy(frozenset(origins), frozenset({port}), tuple(dropped))


def explicit_ui_default_url(config: Settings) -> str | None:
    """``UI_DEFAULT_URL`` 有明確設定（環境變數或 .env）才回它；預設值與空字串都當沒設."""
    if "UI_DEFAULT_URL" not in config.model_fields_set:
        return None
    return config.UI_DEFAULT_URL.strip() or None


def is_ui_origin(origin: str | None, policy: UiOriginPolicy | None = None) -> bool:
    """瀏覽器送來的 Origin 是不是 Touka 自己的網頁；沒給 ``policy`` 就用模組層的名單."""
    if not origin:
        return False
    active = UI_ORIGIN_POLICY if policy is None else policy
    key = _origin_key(origin, HEADER_PATHS)
    if key is None:
        return False
    if key in active.origins:
        return True
    _scheme, host, port = key
    return port in active.ports and _is_local_host(host)


def log_ignored_settings(policy: UiOriginPolicy) -> None:
    """啟動時記一次信任的網頁埠、被丟掉的設定與怎麼修.

    ``main.py`` 在 ``setup_logging()`` 之後呼叫。網頁開在別的埠時，瀏覽器的預檢在 CORS 就被擋，
    後端不會再有記錄，所以先把網頁埠記下來。
    """
    logger.info(
        "🌐 [UI origin] Trusting Touka web pages on port %s (plus %d listed origins). "
        "If the web page runs on another port, set CHAT_PORT.",
        ", ".join(str(port) for port in sorted(policy.ports)),
        len(policy.origins),
    )
    for name in policy.dropped:
        logger.warning(
            "⚠️ [UI origin] Ignored %s: not a valid web port or scheme://host[:port] origin. "
            "Set CHAT_PORT to the port the Touka web page runs on, "
            "or list the page's origin in ALLOWED_ORIGINS.",
            name,
        )


UI_ORIGIN_POLICY = build_ui_origin_policy(
    settings.CHAT_PORT, explicit_ui_default_url(settings), settings.ALLOWED_ORIGINS
)

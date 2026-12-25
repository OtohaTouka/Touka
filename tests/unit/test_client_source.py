"""計次用的來源（ADR-0380）：同一個人不因換寫法變成新來源；標頭只在前面有代理時、兩個對得上才看.

測試用的外面位址要是真的公網位址：Python 3.12 把 203.0.113.x、2001:db8:: 這類文件專用段算成私網。
"""

from __future__ import annotations

import pytest
from src.utils.client_source import UNKNOWN_SOURCE, client_source

GATEWAY = "172.18.0.1"
A, B = "8.8.8.8", "1.1.1.1"


@pytest.mark.parametrize(
    ("peer", "expected"),
    [
        (A, A),
        (f"::ffff:{A}", A),
        ("2606:4700:1:2:aaaa::1", "2606:4700:1:2::/64"),
        ("2606:4700:1:2:bbbb::9", "2606:4700:1:2::/64"),
        ("2606:4700:1:3::1", "2606:4700:1:3::/64"),
        ("fe80::1%eth0", "fe80::/64"),
        ("testclient", UNKNOWN_SOURCE),
        ("", UNKNOWN_SOURCE),
        (None, UNKNOWN_SOURCE),
        ("x" * 5000, UNKNOWN_SOURCE),
    ],
)
def test_the_connection_address(peer: str | None, expected: str) -> None:
    assert client_source(peer, None, None, cloud_mode=False) == expected


@pytest.mark.parametrize(
    ("peer", "real_ip", "forwarded", "cloud", "expected"),
    [
        (GATEWAY, A, A, True, A),  # 官方範本：兩個都是代理寫的
        (GATEWAY, A, f"{B}, {A}", True, A),  # 客人自己先塞了一個，代理接在後面
        (GATEWAY, f" {A} ", f"{B},{A}", True, A),
        ("127.0.0.1", A, A, True, A),
        (GATEWAY, "2606:4700:1:2::1", "2606:4700:1:2::1", True, "2606:4700:1:2::/64"),
        (GATEWAY, B, f"{B}, {A}", True, GATEWAY),  # 只有前一個對得上：不信
        (GATEWAY, A, None, True, GATEWAY),
        (GATEWAY, None, A, True, GATEWAY),
        (GATEWAY, f"{A}, {B}", A, True, GATEWAY),
        (GATEWAY, f"{A}:443", f"{A}:443", True, GATEWAY),
        (GATEWAY, "abc", "abc", True, GATEWAY),
        (B, A, A, True, B),  # 直接從公網連進來的，標頭都是客人自己寫的
        (GATEWAY, A, A, False, GATEWAY),  # 沒開 CLOUD_MODE：和今天一樣
        ("testclient", A, A, True, UNKNOWN_SOURCE),
    ],
)
def test_the_headers(peer, real_ip, forwarded, cloud, expected) -> None:
    assert client_source(peer, real_ip, forwarded, cloud_mode=cloud) == expected

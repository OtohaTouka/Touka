"""打招呼只回應本機的 Host（協議第 5 版，禁令 18：跨切面安全邏輯抽成純函式）.

擋的是網頁用 DNS 重新綁定連到本機：瀏覽器送的 Host 是它自己的網域。容器裡的程式可以假造 Host，
這一層擋不住它，也不是為它設的。
"""

from __future__ import annotations

import pytest
from src.utils.local_bridge_host import is_loopback_host


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "127.0.0.1:8000",
        "localhost",
        "localhost:1",
        "LOCALHOST:8000",
        "LocalHost",
        "[::1]",
        "[::1]:8000",
    ],
)
def test_loopback_hosts_are_accepted(host: str) -> None:
    assert is_loopback_host(host) is True


@pytest.mark.parametrize(
    "host",
    [
        None,
        "",
        "evil.example",
        "evil.example:8000",
        "127.0.0.1.evil.example",
        "127.0.0.1.evil.example:8000",
        "localhost.evil.example",
        "127.0.0.2",
        "::1",
        "[::1",
        "touka-proxy:8000",
        "127.0.0.1:",
        "127.0.0.1:abc",
        "127.0.0.1:8000:1",
        "user@127.0.0.1",
        " 127.0.0.1",
    ],
)
def test_other_hosts_are_refused(host: str | None) -> None:
    assert is_loopback_host(host) is False

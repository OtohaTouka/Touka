"""整份文字一次遮金鑰（``redact_secrets_from_content``）：結果固定，時間和長度成正比.

設定頁讀的 MCP 資源與提示、工具紀錄、本機程式的輸出都用它（靈魂叫 MCP 工具的結果不經過）。JWT 與私鑰
兩條改用線性的找法，結果要和逐條樣式依序取代一字不差。
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from src.protocols.mcp import isolated_stdio
from src.tools.builtin import evolution
from src.utils import secrets
from src.utils.secrets import redact_secrets_from_content
from src.utils.time_utils import get_monotonic_ms

BEGIN = "-----BEGIN RSA PRIVATE KEY-----"
END = "-----END RSA PRIVATE KEY-----"
SK = "sk-" + "k" * 16
JWT = "eyJhbGciOiJ.eyJzdWIiOiIx.c2lnbmF0dXJl"


def _one_pattern_after_another(text: str) -> tuple[str, bool]:
    """結果的定義：每條樣式依序取代，後面的看到的是前面換過的字."""
    shown = text
    for pattern in secrets._CONTENT_SECRET_PATTERNS:
        shown = pattern.sub("<redacted>", shown)
    return shown, shown != text


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        (f"a {BEGIN}\nabc\n{END} b", "a <redacted> b"),
        (f"{BEGIN}1{END} {BEGIN}2{END}", "<redacted> <redacted>"),
        (f"{BEGIN}1{BEGIN}2{END}3", "<redacted>3"),  # 兩個開頭一個結尾：從第一個開頭遮起
        (f"{BEGIN}1{END}{END}", f"<redacted>{END}"),
        (f"{BEGIN}1{END} {BEGIN}2", f"<redacted> {BEGIN}2"),  # 後一把沒有結尾
        ("-----BEGIN EC PRIVATE KEY-----1" + END, "<redacted>"),  # 標籤不必一樣
        (f"{BEGIN}1-----END PUBLIC KEY-----2{END}3", "<redacted>3"),
        ("-----BEGIN PRIVATE KEY----------END PRIVATE KEY-----", "<redacted>"),
        ("-----BEGIN PRIVATE KEYPRIVATE KEY-----" + END, "<redacted>"),
        (f"------{BEGIN}1{END}------", "------<redacted>------"),
        (f"{BEGIN}\n{SK}\n{JWT}\n{END}", "<redacted>"),
        (f"{SK} {BEGIN}1{END} {JWT}", "<redacted> <redacted> <redacted>"),
        (f"{JWT} {JWT}, {JWT}", "<redacted> <redacted>, <redacted>"),
        (f"Bearer {JWT}", "<redacted>"),
        (f"{SK}.{JWT}", "<redacted>.<redacted>"),
        ("eyJ_0Zaaaaa_x._0Zaaaaa._0Zaaaaa", "<redacted>"),  # 三節都有底線
    ],
)
def test_what_is_redacted(text: str, shown: str) -> None:
    assert _one_pattern_after_another(text) == (shown, True)
    assert redact_secrets_from_content(text) == (shown, True)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "一般文字",
        BEGIN,
        f"{BEGIN}\nabc\n",  # 沒有結尾的不遮
        f"{BEGIN}1{BEGIN}2",
        END,
        f"{END}1{BEGIN}",
        f"{BEGIN}1-----END PUBLIC KEY-----",
        f"{BEGIN}1-----END RSA PRIVATE KEY----",
        "-----BEGIN PRIVATE KEY-----END PRIVATE KEY-----",  # 五個「-」不能兩邊共用
        "-----BEGIN rsa PRIVATE KEY-----1" + END,
        "-----BEGIN PUBLIC KEY-----1-----END PUBLIC KEY-----",
        "<redacted>",
        "eyJhbGciOiJ.eyJzdWIiOiIx",
    ],
)
def test_what_is_left_alone(text: str) -> None:
    assert _one_pattern_after_another(text) == (text, False)
    assert redact_secrets_from_content(text) == (text, False)


def test_every_mix_of_pieces_is_the_same_as_one_pattern_after_another() -> None:
    """一條樣式換過的字會影響後面的樣式：順序、個數與第二個回傳值都要一樣."""
    pieces = [
        BEGIN, END, "-----BEGIN ", "-----END ", "PRIVATE KEY", "-----", " ", "x", "\n", "中",
        SK, JWT, "eyJ" + "a" * 8, "." + "b" * 8, "Bearer ", "Authorization: Basic ",
    ]  # fmt: skip
    changed = 0
    for mix in itertools.product(pieces, repeat=4):
        text = "".join(mix)
        expected = _one_pattern_after_another(text)
        assert redact_secrets_from_content(text) == expected, text
        changed += expected[1]
    assert changed > 10_000


def test_a_missing_end_is_looked_for_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """往後找不到結尾，後面的開頭也不會有：找一次就停（數次數，不靠計時）."""
    looked: list[int] = []
    real = secrets._PRIVATE_KEY_END

    class Counted:
        def search(self, text: str, at: int) -> Any:
            looked.append(at)
            return real.search(text, at)

    monkeypatch.setattr(secrets, "_PRIVATE_KEY_END", Counted())
    text = f"{BEGIN}1{END}" + f"{BEGIN}\n" * 1_000
    assert redact_secrets_from_content(text) == ("<redacted>" + f"{BEGIN}\n" * 1_000, True)
    assert len(looked) == 2


def test_long_text_pauses_after_every_pattern(monkeypatch: pytest.MonkeyPatch) -> None:
    """在執行緒裡跑時，別的工作靠這些停頓才搶得到；短的不停，主迴圈上叫的都是短的."""
    pauses: list[float] = []
    monkeypatch.setattr(secrets.time, "sleep", pauses.append)
    redact_secrets_from_content("。" * (64 * 1024))
    assert pauses == []
    redact_secrets_from_content("。" * (64 * 1024 + 1))
    assert len(pauses) == len(secrets._CONTENT_SECRET_PATTERNS)
    assert min(pauses) >= 0.001


@pytest.mark.parametrize(
    "read_bytes", [isolated_stdio.MCP_STDERR_READ_BYTES, evolution._STDERR_READ_BYTES]
)
def test_one_line_of_error_output_never_pauses(
    monkeypatch: pytest.MonkeyPatch, read_bytes: int
) -> None:
    """演化工具的錯誤輸出在主迴圈上遮：留著的半行再加一次讀到的，也不會長到要停."""
    pauses: list[float] = []
    monkeypatch.setattr(secrets.time, "sleep", pauses.append)
    shown: list[int] = []

    def sanitize(text: str) -> str:
        shown.append(len(text))
        return redact_secrets_from_content(text)[0]

    log = isolated_stdio.StderrLog("evolution", (), sanitize)
    log.feed(b"a" * isolated_stdio.MCP_STDERR_LOG_LINE_BYTES)
    log.feed(b"b" * (read_bytes - 1) + b"\n")
    assert shown == [isolated_stdio.MCP_STDERR_LOG_LINE_BYTES + read_bytes - 1]
    assert pauses == []


LONG = 400_000
UNITS = [
    "a", "a_", " ", "\n", "-", "-eyJ", "eyJaaaaaaaa-", "eyJaaaaaaaa.aaaaaaaa.-", "-----BEGIN A",
    f"{BEGIN}\n", f"{BEGIN}-----END A", "-----BEGIN PRIVATE KEY", "Bearer ", "Bearer\u3000",
    "Authorization: Basic ", "sk-", "sk-----------", "xoxb-", "ghp_", "AIza", "AKIA",
]  # fmt: skip


@pytest.mark.parametrize("unit", UNITS, ids=range(len(UNITS)))
def test_long_text_takes_time_that_grows_with_its_length(unit: str) -> None:
    """本機都在 0.1 秒以內，門檻在慢的 CI 也有餘裕."""
    text = unit * (LONG // len(unit))
    started = get_monotonic_ms()
    redact_secrets_from_content(text)
    assert get_monotonic_ms() - started < 2_000

"""背景指令給畫面看的文字（ADR-0363 PR 2b；純函式）：先遮金鑰再截短."""

from __future__ import annotations

import re

from src.utils.secret_text import redact_credentials
from src.utils.secrets import redact_secrets_from_content

SHOWN_CHARS = 200
READ_CHARS = 4_000  # 只看這麼多：遮金鑰的樣式遇到很長的文字會慢
_CONTROL = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"  # 顏色、移動游標
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"  # 視窗標題、連結
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"
)


def _clean(text: str) -> str:
    """拿掉控制字元（會把金鑰切開）再遮金鑰."""
    return redact_credentials(redact_secrets_from_content(_CONTROL.sub("", text))[0])


def shown_command(command: str) -> str:
    """指令的開頭，換行與連續空白併成一格."""
    return " ".join(_clean(command[:READ_CHARS]).split())[:SHOWN_CHARS]


def last_line(tail: str) -> str | None:
    """輸出最後一行有字的（進度列用歸位字元蓋掉自己，只看最後一次）；很長的看結尾，沒有就是 None."""
    lines = [line.strip() for line in re.split(r"[\r\n]+", _clean(tail[-READ_CHARS:]))]
    return next((line[-SHOWN_CHARS:] for line in reversed(lines) if line), None)

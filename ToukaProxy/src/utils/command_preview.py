"""背景指令給畫面看的文字（ADR-0363 PR 2b；純函式）：先遮金鑰再截短."""

from __future__ import annotations

import re

from src.utils.secret_text import redact_credentials
from src.utils.secrets import SecretScanIncompleteError, mask_found_secrets

SHOWN_CHARS = 200
READ_CHARS = 4_000  # 只看這麼多：遮金鑰的樣式遇到很長的文字會慢
_CONTROL = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"  # 顏色、移動游標
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"  # 視窗標題、連結
    r"|\x1b[ -/]*[0-~]"  # 選字集、記住和回到游標位置
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"
)


def _clean(text: str) -> str:
    """拿掉控制字元（會把金鑰切開）再遮金鑰；私鑰從開頭遮到最後，掃不完就整段不給."""
    try:
        return redact_credentials(mask_found_secrets(_CONTROL.sub("", text)))
    except SecretScanIncompleteError:
        return "<redacted>"


def shown_command(command: str) -> str:
    """指令的開頭，換行與連續空白併成一格；很長的不看最後一個字（可能是切了一半的金鑰）."""
    words = _clean(command[:READ_CHARS]).split()
    if len(command) > READ_CHARS and len(words) > 1:
        words.pop()
    return " ".join(words)[:SHOWN_CHARS]


def last_line(tail: str) -> str | None:
    """輸出最後一行有字的（進度列用歸位字元蓋掉自己，只看最後一次）；很長的看結尾，沒有就是 None."""
    text = _clean(tail[-READ_CHARS:])
    if len(tail) >= READ_CHARS:
        text = re.sub(r"\A\S+\s", "", text)  # 前面被切掉了：第一個字可能是半截金鑰
    lines = [line.strip() for line in re.split(r"[\r\n]+", text)]
    return next((line[-SHOWN_CHARS:] for line in reversed(lines) if line), None)

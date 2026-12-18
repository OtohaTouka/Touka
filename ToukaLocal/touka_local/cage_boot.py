"""靈魂寫的指令：哪些收、哪些不收（ADR-0353 PR 4c-1）。

看不見的字元會讓人在核准視窗看到的和真的執行的不一樣，所以一律不收，不是挑出來標記。
PR 4c-2 的開頭那段在籠子裡用同一條規則再檢查一次；規則寫成 Python 與 .NET 都懂的正規式。
"""

from __future__ import annotations

import re
from typing import Final

from touka_local.errors import Refused

MAX_COMMAND_BYTES: Final = 16 * 1024
# 控制字元（換行與 tab 可以，``\r`` 只能接著 ``\n``）、看不見的、改變顯示方向的、
# 只有 Unicode 當成換行的
_NOT_TAKEN: Final = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u00ad\u061c\u200b-\u200f\u2028-\u202e"
    r"\u2060-\u2069\ufeff]|\r(?!\n)"
)


def check_command(text: str) -> None:
    """長度（算 UTF-8 的位元組）與字元；單獨的代理字元寫不成 UTF-8，也不收。"""
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise Refused("run_command_text") from exc
    if not text.strip() or size > MAX_COMMAND_BYTES:
        raise Refused("run_command_size")
    if _NOT_TAKEN.search(text) is not None:
        raise Refused("run_command_text")

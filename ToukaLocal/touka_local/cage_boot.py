"""靈魂寫的指令：哪些收、哪些不收（ADR-0353 PR 4c-1）。

看不見的字元會讓人或審查員看到的和真的執行的不一樣，所以一律不收，不是挑出來標記。哪些算看不見
和檔名用同一個判斷（``paths.is_hidden_character``）。PR 4c-2 的開頭那段在籠子裡用同一組測資再檢查
一次：用這個函式把全部的碼點問一遍，產生 .NET 的寫法（U+FFFF 之後的是兩個代理字元）；只看
``paths.py`` 那張表會漏掉照 Unicode 類別判斷的。
"""

from __future__ import annotations

from typing import Final

from touka_local.errors import Refused
from touka_local.paths import is_hidden_character

MAX_COMMAND_BYTES: Final = 16 * 1024
_LAYOUT: Final = "\n\t"
# 沒有點的點字：不在「看不見」的表裡，看起來就是一個空白
_EMPTY_BRAILLE: Final = "\u2800"


def check_command(text: str) -> None:
    """長度（算 UTF-8 的位元組）與字元；單獨的代理字元寫不成 UTF-8，也不收。"""
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise Refused("run_command_text") from exc
    if not text.strip() or size > MAX_COMMAND_BYTES:
        raise Refused("run_command_size")
    # ``\r`` 只能接著 ``\n``
    for character in text.replace("\r\n", "\n"):
        if character in _LAYOUT:
            continue
        if is_hidden_character(character) or character == _EMPTY_BRAILLE:
            raise Refused("run_command_text")

"""看不見的字元判斷（ADR-0335 開發者通道的公告、ADR-0340 E3 給審查員的規則；禁令 18：純函式）.

控制字元、格式字元（零寬、改變顯示方向、Unicode tag）、私用、代理對、未指派、行與段落分隔字元都算；
人看不到，模型卻讀得到，可以用來夾帶文字。
"""

from __future__ import annotations

import unicodedata
from typing import Final

HIDDEN_CATEGORIES: Final = frozenset({"Cc", "Cf", "Co", "Cs", "Cn", "Zl", "Zp"})

# 看不見、類別卻不在上面的字元（Unicode Default_Ignorable_Code_Point 裡不是 Cf 的部分）：組合字
# 用的 CGJ、韓文填充字、高棉文的兩個母音記號、蒙古文的選擇符、異體字選擇符。240 個異體字選擇符
# 能把任意位元組藏成看不見的內容。表情符號要用的 FE0E／FE0F 不算。``ignorable=True`` 才算進來
# （給審查員的規則，ADR-0340 E3）；開發者通道的公告不變。
IGNORABLE_RANGES: Final = (
    range(0x034F, 0x0350),
    range(0x115F, 0x1161),
    range(0x17B4, 0x17B6),
    range(0x180B, 0x1810),
    range(0x3164, 0x3165),
    range(0xFE00, 0xFE0E),
    range(0xFFA0, 0xFFA1),
    range(0xE0100, 0xE01F0),
)


def is_hidden_character(ch: str, *, allowed: str = "", ignorable: bool = False) -> bool:
    """單一個字是不是 ``allowed`` 以外的看不見的字元（審批卡的記號也用它，ADR-0346）。"""
    if ch in allowed:
        return False
    if unicodedata.category(ch) in HIDDEN_CATEGORIES:
        return True
    return ignorable and any(ord(ch) in span for span in IGNORABLE_RANGES)


def has_hidden_characters(text: str, *, allowed: str = "", ignorable: bool = False) -> bool:
    """``text`` 裡有 ``allowed`` 以外的看不見的字元（``ignorable`` 見 ``IGNORABLE_RANGES``）。"""
    return any(is_hidden_character(ch, allowed=allowed, ignorable=ignorable) for ch in text)


def remove_hidden_characters(
    text: str, *, allowed: str = "", ignorable: bool = False
) -> tuple[str, int]:
    """拿掉 ``allowed`` 以外的看不見的字元；回（剩下的文字, 拿掉幾個）。"""
    kept = "".join(
        ch for ch in text if not is_hidden_character(ch, allowed=allowed, ignorable=ignorable)
    )
    return kept, len(text) - len(kept)


# 顯示時跳脫（ADR-0341 PR 4b 的 git 工具；跳脫的字元同前端 ``lib/git_display.ts``）：看不見的字元
# （含 ``IGNORABLE_RANGES``）、一般空白以外的空白（不換行空白、全形空白等）與點字空白都寫成跳脫碼
_ESCAPED_CATEGORIES: Final = HIDDEN_CATEGORIES | {"Zs"}
_BLANK_LOOKING: Final = frozenset({chr(0x2800)})  # 點字空白：看起來是空白，類別卻是 So
# 一般文字（commit 訊息、diff 的行）照樣顯示：tab、全形空白、表情符號的兩個選擇符；名稱（檔名、
# 分支）也跳脫它們（``main`` 加 U+FE0F 在畫面上就是 ``main``）
_TEXT_KEEPS: Final = frozenset({"\t", chr(0x3000), chr(0xFE0E), chr(0xFE0F)})


def _escaped(ch: str, name: bool) -> bool:
    if ch == " " or (not name and ch in _TEXT_KEEPS):
        return False
    if unicodedata.category(ch) in _ESCAPED_CATEGORIES or ch in _BLANK_LOOKING or ch in _TEXT_KEEPS:
        return True
    return any(ord(ch) in span for span in IGNORABLE_RANGES)


def escape_hidden(text: str, *, name: bool = False) -> str:
    r"""把看不見的字元與一般空白以外的空白寫成 ``\u{XXXX}``（至少 4 位十六進位）.

    結尾是 ``}``：緊接在後的字是新的字的開頭，開頭要字邊界的金鑰樣式（``ghp_``、``sk-``、``AKIA``）
    照樣比得到（前端給人看，寫成 ``\uXXXX``，跳脫的字元相同）。反斜線寫成兩個（跳脫碼才不會
    被偽造）；一般空白照原樣。``name`` 是 False 時另外留下 ``_TEXT_KEEPS``。
    """
    out: list[str] = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif _escaped(ch, name):
            out.append(f"\\u{{{ord(ch):04x}}}")
        else:
            out.append(ch)
    return "".join(out)

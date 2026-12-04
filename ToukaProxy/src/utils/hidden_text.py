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

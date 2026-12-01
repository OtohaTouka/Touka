"""看不見的字元判斷（ADR-0335 開發者通道的公告、ADR-0340 E3 給審查員的規則；禁令 18：純函式）.

控制字元、格式字元（零寬、改變顯示方向、Unicode tag）、私用、代理對、未指派、行與段落分隔字元都算；
人看不到，模型卻讀得到，可以用來夾帶文字。
"""

from __future__ import annotations

import unicodedata
from typing import Final

HIDDEN_CATEGORIES: Final = frozenset({"Cc", "Cf", "Co", "Cs", "Cn", "Zl", "Zp"})


def _hidden(ch: str, allowed: str) -> bool:
    return ch not in allowed and unicodedata.category(ch) in HIDDEN_CATEGORIES


def has_hidden_characters(text: str, *, allowed: str = "") -> bool:
    """``text`` 裡有 ``allowed`` 以外的看不見的字元。"""
    return any(_hidden(ch, allowed) for ch in text)


def remove_hidden_characters(text: str, *, allowed: str = "") -> tuple[str, int]:
    """拿掉 ``allowed`` 以外的看不見的字元；回（剩下的文字, 拿掉幾個）。"""
    kept = "".join(ch for ch in text if not _hidden(ch, allowed))
    return kept, len(text) - len(kept)

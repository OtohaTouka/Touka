"""靈魂寫的字怎麼給人看（ADR-0353 PR 4d）：指令、輸入內容、位置、靈魂的名稱。不碰 tkinter。

看到的和真的會跑的要對得上，所以不列「哪些字容易看錯」（有上萬個，漏一個就看錯），反過來：除了鍵盤
上的字與常用的中日韓文字，一律塗底色或寫成編號。小幫手自己的記號用 ``⟦⟧``，靈魂打的這兩個字會被
寫成編號，所以假造不了。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Final

from touka_local.paths import is_hidden_character

# 怎麼顯示：照原樣、命令列裡有作用的符號、要看清楚的字、寫成編號的、摺起來的空白
PLAIN: Final = "plain"
ACTS: Final = "acts"
ODD: Final = "odd"
SPELLED: Final = "spelled"
FOLDED: Final = "folded"

# 常用的中日韓文字：漢字、平假名、片假名、韓文。注音、半形片假名與韓文、相容漢字不在裡面
_PLAIN_LETTERS: Final = (
    (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF),
    (0x3041, 0x3096),
    (0x30A1, 0x30FA),
    (0xAC00, 0xD7A3),
)
# 上面那幾段裡像 | / \ ^ < = 的。「一」「二」太常見，不算
_LIKE_A_SYMBOL: Final = frozenset("丨丶丿乀乁亅へヘくニノ")
_ACTING: Final = frozenset("&|<>^%")
_OUR_MARKS: Final = frozenset("⟦⟧")
# 沒有點的點字：看起來就是一個空白
_EMPTY_BRAILLE: Final = "\u2800"
# 這幾種方向的字會讓旁邊的符號左右對調
_RIGHT_TO_LEFT: Final = frozenset({"R", "AL", "AN"})
_LAST_OF_THE_FIRST_PLANE: Final = 0xFFFF
# 連續的空白到這麼多都照原樣，再多就摺起來
BLANK_SHOWN: Final = 39
_LONG_BLANK: Final = re.compile(rf"([ \t]{{{BLANK_SHOWN + 1},}})")
_MINUTE: Final = 60
_HOUR: Final = 3600


@dataclass(frozen=True)
class Piece:
    """``given`` 是原文，``shown`` 是給人看的；``tag`` 是怎麼顯示。"""

    tag: str
    given: str
    shown: str


def _look(character: str, acting: frozenset[str]) -> tuple[str, str]:
    """（怎麼顯示、寫成編號時叫什麼）。"""
    code, category = ord(character), unicodedata.category(character)
    if character in acting:
        return ACTS, ""
    if " " <= character <= "~" or character in "\t\n":
        return PLAIN, ""
    if category[0] == "Z" or character == _EMPTY_BRAILLE:
        return SPELLED, "特殊空白"
    if is_hidden_character(character):
        return SPELLED, "看不見的字"
    if category[0] == "M":
        return SPELLED, "疊字記號"
    if unicodedata.bidirectional(character) in _RIGHT_TO_LEFT:
        return SPELLED, "由右到左的字"
    # 第一平面以外的字，Tk 不一定畫得出來
    if (
        category[0] == "C"
        or code > _LAST_OF_THE_FIRST_PLANE
        or character in _OUR_MARKS | {"\ufffc"}
    ):
        return SPELLED, "特殊字"
    if character not in _LIKE_A_SYMBOL and any(low <= code <= high for low, high in _PLAIN_LETTERS):
        return PLAIN, ""
    return ODD, ""


def _piece(tag: str, name: str, given: str) -> Piece:
    if tag != SPELLED:
        return Piece(tag, given, given)
    # 同一種連在一起的寫幾個就好：全是這種字的名稱，不會變成幾千個字
    what = f"U+{ord(given):04X}" if len(given) == 1 else f"{len(given)} 個"
    return Piece(tag, given, f"⟦{name} {what}⟧")


def pieces(text: str, acting: frozenset[str] = frozenset()) -> list[Piece]:
    """切成一段一段，同一種的連在一起。``given`` 接起來就是原文。"""
    found: list[Piece] = []
    for part in _LONG_BLANK.split(text):
        if _LONG_BLANK.fullmatch(part):
            found.append(Piece(FOLDED, part, f"⟦空白 {len(part)} 個⟧"))
            continue
        kind, start = ("", ""), 0
        for at, character in enumerate(part):
            this = _look(character, acting)
            if this != kind and at > start:
                found.append(_piece(*kind, part[start:at]))
                start = at
            kind = this
        if part:
            found.append(_piece(*kind, part[start:]))
    return found


def command_pieces(text: str) -> list[Piece]:
    """指令：命令列裡有作用的符號另外標出來。"""
    return pieces(text, _ACTING)


def flat(text: str, limit: int) -> str:
    """放在一行標籤裡的：看不清楚的照樣寫成編號，太長的截短。"""
    shown = "".join(piece.shown for piece in pieces(text)).replace("\n", " ").replace("\t", " ")
    return shown if len(shown) <= limit else f"{shown[:limit]}…"


def duration_text(seconds: float) -> str:
    """跑了多久。"""
    whole = int(seconds)
    if whole < _MINUTE:
        return f"{whole} 秒"
    hours, minutes = whole // _HOUR, whole % _HOUR // _MINUTE
    parts = ((hours, "小時"), (minutes, "分"))
    return " ".join(f"{amount} {unit}" for amount, unit in parts if amount)

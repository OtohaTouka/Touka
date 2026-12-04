"""審批卡上的字怎麼畫、哪些寫法畫不了（ADR-0346；禁令 18：純函式、沒有 I/O）.

卡片要照執行端的讀法顯示參數，執行端卻不只一種（bash、PowerShell、Python、pip，MCP 的不知道）：

- ``render``：畫成 ``⟨U+XXXX⟩`` 的有看不見的字（``utils.hidden_text``）、ASCII 空白以外的空白、
  畫成空白的符號、沒有可見底字的附加符號、右到左的字（雙向類別 R、AL、AN：卡上就沒有會重排的字）、
  和英文符號一樣的字、卡片自己的記號 ``⟨``、``⏎`` 與長得像 ``⏎`` 的箭頭（記號冒充不了）。只有 LF
  換行：內容欄位是真的換行，其他欄位畫成 ``⏎``。
- ``problems``：卡片畫不出執行端讀法的寫法。任何值：各執行端看法不一的換行字。會被執行的欄位：
  井號的前一字、行尾反斜線或反引號到換行之間，只信任「看得見的字」（``plainly_visible``，預設拒絕）。

前端照字串原樣顯示；參數格的外框要維持由左到右（不得加 ``dir=auto`` 或
``unicode-bidi: plaintext``）。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Final

from src.utils.hidden_text import is_hidden_character
from src.utils.model_text import LINE_BREAK_MARK

MARK_OPEN: Final = chr(0x27E8)
MARK_CLOSE: Final = chr(0x27E9)
# 各執行端看法不一的換行字（``str.splitlines()`` 會切、但不是 LF 也不是 CRLF）：bash 都當成一般字；
# Python 只把單獨的 CR 當換行；pip 讀 requirements 用 splitlines；PowerShell 把 CR 當換行、把 VT、FF
# 與 U+2028 當空白。卡片怎麼畫都會騙到其中一種，所以不跳卡
AMBIGUOUS_BREAKS: Final = frozenset(
    {"\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", chr(0x2028), chr(0x2029)}
)
# 單獨的 CR（CRLF 的 CR 不算）與其他換行字；由上面的集合產生，只有一份清單
_AMBIGUOUS_BREAK: Final = re.compile(
    "\r(?!\n)|[" + "".join(sorted(AMBIGUOUS_BREAKS - {"\r"})) + "]"
)
# 字型會畫成空白的可見字：點字空白、空音符，以及設計上就是空白的埃及象形文字（Lo，不加進來就會被
# 當成「看得見的字」）。不求窮盡；測試把名稱含 BLANK、FILLER、SPACE 的字和審過的清單比對
BLANK_LOOKING: Final = frozenset({chr(0x2800), chr(0x1D159), chr(0x13441), chr(0x13442)})
# 卡片自己的記號與長得像 ⏎ 的箭頭：模型打出來也畫成記號
CARD_MARK_LOOKALIKES: Final = frozenset(
    {MARK_OPEN, LINE_BREAK_MARK, chr(0x21B5), chr(0x2B90), chr(0x21B2), chr(0x2936)}
)
# 接在符號（So）後面才看得出來的表情符號選擇符；接在其他字後面就看不見
EMOJI_SELECTORS: Final = frozenset({chr(0xFE0E), chr(0xFE0F)})
RTL_BIDI_CLASSES: Final = frozenset({"R", "AL", "AN"})
# 「看得見的字」NFKC 後不能含的 shell 符號（註解、續行、分隔、重導、子殼）
_SHELL_SIGNIFICANT: Final = frozenset(";&|()<>#\\`")
_CONTINUATION: Final = frozenset("\\`")
_BLANKS: Final = ("", " ", "\t", "\n")
# PEP 263 的編碼宣告：Python 讀檔時照它解碼，UTF-7 能把看得見的 +AAo- 變成換行。Python 只看前兩行，
# 但指令裡用 heredoc 寫的檔案，宣告可能在任何一行，所以每一行都看
_CODING: Final = re.compile(r"^[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)", re.ASCII | re.MULTILINE)
# UTF-8 的寫法（轉小寫、底線換成連字號後；另外 utf-8- 開頭的也算，同 Python 的 get_normal_name）。
# 只比對寫法、不查編碼表：查不認得的名字會試著匯入模組，結果還會存進不會清的快取
_UTF8_NAMES: Final = frozenset({"utf-8", "utf8", "u8", "utf", "cp65001", "utf8-ucs2", "utf8-ucs4"})
# 同一個字的判斷會重複很多次（大檔裡的井號、換行）：記住最近用過的字
_CHAR_CACHE: Final = 4096


@dataclass(frozen=True)
class Rendered:
    """畫好的字與沒畫出來的原字數（``hidden`` > 0 就是截斷了）。"""

    text: str
    hidden: int

    @property
    def cut(self) -> bool:
        """有沒有截斷。"""
        return self.hidden > 0


def marker(ch: str) -> str:
    """一個字的記號：``⟨U+XXXX⟩``（大寫十六進位、至少 4 位）。"""
    return f"{MARK_OPEN}U+{ord(ch):04X}{MARK_CLOSE}"


def _same_as_ascii(ch: str) -> bool:
    """非 ASCII、Unicode 認定等同 ASCII 的字：NFKC 是井號，或 NFC 就是 ASCII（希臘問號等）。"""
    if ch.isascii():
        return False
    return unicodedata.normalize("NFKC", ch) == "#" or unicodedata.normalize("NFC", ch).isascii()


@lru_cache(maxsize=_CHAR_CACHE)
def _always_marked(ch: str) -> bool:
    """不看前後文就要畫成記號的字（tab 與 LF 不算）。"""
    if ch in "\t\n":
        return False
    if is_hidden_character(ch, ignorable=True):
        return True
    if unicodedata.category(ch) == "Zs" and ch != " ":
        return True
    if ch in BLANK_LOOKING or ch in CARD_MARK_LOOKALIKES:
        return True
    return unicodedata.bidirectional(ch) in RTL_BIDI_CLASSES or _same_as_ascii(ch)


def _combining(ch: str) -> bool:
    return unicodedata.category(ch).startswith("M")


def _marked_after(ch: str, prev: str, prev_marked: bool) -> bool:
    """接在 ``prev`` 後面的 ``ch`` 要不要畫成記號（附加符號要看它前面有沒有可見的底字）。"""
    if _always_marked(ch):
        return True
    if not _combining(ch):
        return False
    if prev in _BLANKS or prev_marked:
        return True
    return ch in EMOJI_SELECTORS and unicodedata.category(prev) != "So"


def marked_flags(text: str) -> list[bool]:
    """每個字要不要畫成記號（只看它前面的字，所以前綴的結果和整段相同）。"""
    flags: list[bool] = []
    prev, prev_marked = "", False
    for ch in text:
        prev_marked = _marked_after(ch, prev, prev_marked)
        flags.append(prev_marked)
        prev = ch
    return flags


def marked_at(text: str, j: int) -> bool:
    """第 ``j`` 個字要不要畫成記號，和 ``marked_flags(text)[j]`` 相同，但只往前走到附加符號串的開頭.

    不是附加符號的字要不要標不看前文，所以從那裡往後算就夠；大檔不用整段算。
    """
    start = j
    while start > 0 and _combining(text[start]):
        start -= 1
    prev, marked = (text[start - 1] if start > 0 else ""), False
    for i in range(start, j + 1):
        ch = text[i]
        marked = _marked_after(ch, prev, marked)
        prev = ch
    return marked


def _piece(text: str, i: int, flag: bool, *, multiline: bool, name: bool) -> tuple[str, int]:
    """第 ``i`` 個字畫成什麼、吃掉幾個原字（CRLF 一起吃）。"""
    ch = text[i]
    newline = "\n" if multiline else LINE_BREAK_MARK
    if ch == "\r" and text[i + 1 : i + 2] == "\n":
        return marker(ch) + newline, 2
    if ch == "\n":
        return newline, 1
    if flag or (name and ch in " \t"):
        return marker(ch), 1
    return ch, 1


def render(text: str, *, multiline: bool, limit: int | None, name: bool = False) -> Rendered:
    """畫成卡上的字，最多 ``limit`` 個（照畫好的長度算、不切開記號；None＝不限）.

    每個原字至少畫成一個字，所以只要讀前 ``limit + 1`` 個原字就夠。``name``（參數名稱）時空白與
    tab 也畫成記號：前端名稱那格會摺疊空白。
    """
    head = text if limit is None else text[: limit + 1]
    flags = marked_flags(head)
    out: list[str] = []
    size, i = 0, 0
    while i < len(head):
        piece, step = _piece(head, i, flags[i], multiline=multiline, name=name)
        if limit is not None and size + len(piece) > limit:
            break
        out.append(piece)
        size += len(piece)
        i += step
    return Rendered("".join(out), len(text) - i)


@lru_cache(maxsize=_CHAR_CACHE)
def plainly_visible(ch: str) -> bool:
    """「看得見的字」：井號的前一字、續行到換行之間，卡片只信任這些（預設拒絕）.

    ASCII 可見字；或非 ASCII 的文字、數字、標點，不會被畫成記號、不是全形（F）、不是寬的標點
    （中文標點在等寬字型裡看起來像隔了空白），NFKC 後也不含 shell 符號或空白。附加符號不算（由
    呼叫端往前找底字）。
    """
    if "!" <= ch <= "~":
        return True
    if ch.isascii() or _always_marked(ch):
        return False
    category = unicodedata.category(ch)
    if category[0] not in "LNP":
        return False
    width = unicodedata.east_asian_width(ch)
    if width == "F" or (width == "W" and category[0] == "P"):
        return False
    folded = unicodedata.normalize("NFKC", ch)
    return not any(c in _SHELL_SIGNIFICANT or c.isspace() for c in folded)


def _looks_like_continuation(ch: str) -> bool:
    if ch.isascii():
        return False
    return any(unicodedata.normalize(form, ch) in _CONTINUATION for form in ("NFKC", "NFC"))


def _hash_trusted(text: str, i: int) -> bool:
    """第 ``i`` 個字（井號）前面是行首、空白，或看得見的字（附加符號往前找底字）。"""
    j = i - 1
    if j < 0 or text[j] in _BLANKS or "!" <= text[j] <= "~":
        return True  # ASCII 可見字從不被標記
    if marked_at(text, j):
        return False  # 被標記的字優先：不再往前找底字
    while j >= 0 and _combining(text[j]):
        j -= 1
    return j >= 0 and plainly_visible(text[j])


def _continuation_broken(text: str, lf: int) -> bool:
    """LF 往前跳過不是「看得見的字」的一段，碰到反斜線或反引號；或中間有長得像的字。"""
    if lf >= 2 and text[lf - 2 : lf] == "`\r":
        return False  # 反引號＋CRLF：PowerShell 的續行
    j, skipped = lf - 1, 0
    while j >= 0 and text[j] != "\n" and not plainly_visible(text[j]):
        if _looks_like_continuation(text[j]):
            return True
        j, skipped = j - 1, skipped + 1
    return skipped > 0 and j >= 0 and text[j] in _CONTINUATION


def _foreign_coding(text: str) -> str | None:
    """有一行宣告了 UTF-8 以外的原始碼編碼就回它的名字（認不得的也算；只比對寫法）."""
    for match in _CODING.finditer(text):
        name = match.group(1).lower().replace("_", "-")
        if name not in _UTF8_NAMES and not name.startswith("utf-8-"):
            return match.group(1)
    return None


def _codes(chars: set[str]) -> str:
    return ", ".join(f"U+{ord(c):04X}" for c in sorted(chars))


def problems(text: str, *, executed: bool) -> tuple[str, ...]:
    """卡片畫不出執行端讀法的地方（整段原字串）；``executed`` 是會被執行的欄位."""
    found: list[str] = []
    breaks = {m.group() for m in _AMBIGUOUS_BREAK.finditer(text)}
    if breaks:
        found.append(f"line break ({_codes(breaks)})")
    if not executed:
        return tuple(found)
    # 只看每個井號與 LF 前面那一段（大檔不卡事件迴圈）
    before_hash = {
        text[m.start() - 1] for m in re.finditer("#", text) if not _hash_trusted(text, m.start())
    }
    if before_hash:
        found.append(f"'#' right after {_codes(before_hash)}")
    coding = _foreign_coding(text)
    if coding:
        found.append(f"source encoding declaration ({coding})")
    if any(_continuation_broken(text, m.start()) for m in re.finditer("\n", text)):
        found.append("line-end backslash or backtick not followed directly by the line break")
    return tuple(found)

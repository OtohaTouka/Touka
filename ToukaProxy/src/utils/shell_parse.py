"""照 shell 規則拆句、去掉引號（純函式，禁令 18）：底線（``hard_floor``）與「只看不改」共用一份.

從 ``hard_floor`` 搬來（ADR-0371），拆法一字不變。``shell_words`` 另外記下每個字有沒有沒加引號的
萬用字元（``*``、``?``）與 ``[``，給只看不改的判斷用（``readonly_command``）；它只照 POSIX 拆，
因為執行器一律跑 Linux 的 bash（日後執行器改跑別的 shell，那個判斷就不得套用）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

_SHELL_OPERATORS: Final = frozenset("();<>|&\n\r`")  # 沒有引號時分句；< > 是重導向
_SHELL_PLAIN_RE: Final = re.compile(r"[^\s\\'\"$();<>|&`]+")  # POSIX：反斜線是跳脫
_WINDOWS_PLAIN_RE: Final = re.compile(r"[^\s'\"$();<>|&`]+")  # cmd、PowerShell：反斜線是路徑
_DOUBLE_QUOTED_RE: Final = re.compile(r'[^"\\]+')
_DOUBLE_QUOTE_ESCAPES: Final = frozenset('"\\$`')  # 雙引號裡反斜線只跳脫這幾個
_REDIRECT_OP_RE: Final = re.compile(r"&?[<>]+[&|-]?")  # 2>&1、> out、<<-EOF、<<<'x'、&>


@dataclass(frozen=True)
class ShellWord:
    """拆出來的一個字：去掉引號後的文字，加上沒加引號的部分有沒有萬用字元或 ``[``."""

    text: str
    globbed: bool  # 有沒加引號的 * 或 ?
    bracket: bool  # 有沒加引號的 [


def shell_statements(text: str, *, posix: bool = True) -> list[list[str]] | None:
    """拆成一句一句、去掉引號（``posix`` 時反斜線是跳脫）；引號不成對回 None。

    不在引號裡的 ``; & | ( )``、換行才分句；重導向連同目標略過；``$(…)``、反引號整段留在詞裡。
    """
    statements = _tokenize(text, posix=posix)
    return None if statements is None else [[w.text for w in s] for s in statements]


def shell_words(text: str) -> list[list[ShellWord]] | None:
    """照 POSIX 拆句（同 ``shell_statements``），每個字多帶萬用字元的標記；引號不成對回 None."""
    return _tokenize(text, posix=True)


def _tokenize(text: str, *, posix: bool) -> list[list[ShellWord]] | None:
    statements: list[list[ShellWord]] = [[]]
    word: list[str] = []
    marks: list[str] = []  # 這個字沒加引號的普通字元
    in_word, i = False, 0
    parens = paren_pairs(text) if "$(" in text else {}
    while i < len(text):
        end = _substitution_end(text, i, parens)
        if end < 0 and (text[i] in _SHELL_OPERATORS or text[i].isspace()):
            redirect = text[i] in "<>" or text.startswith("&>", i)
            if in_word and not (redirect and "".join(word).isdigit()):  # 2>、0< 的數字不是詞
                statements[-1].append(_word(word, marks))
            word, marks, in_word = [], [], False
            i = _redirect_end(text, i, posix=posix) if redirect else i + 1
            if not redirect and text[i - 1] in _SHELL_OPERATORS:
                statements.append([])
        elif end > 0:
            word.append(text[i:end])
            i, in_word = end, True
        elif text[i] == "#" and not in_word:  # 註解到行尾
            i = text.find("\n", i) % (len(text) + 1)
        else:
            i, in_word = _read_word_part(text, i, word, posix=posix, marks=marks), True
        if i < 0:
            return None
    if in_word:
        statements[-1].append(_word(word, marks))
    return [s for s in statements if s]


def _word(parts: list[str], marks: list[str]) -> ShellWord:
    plain = "".join(marks)
    return ShellWord("".join(parts), globbed="*" in plain or "?" in plain, bracket="[" in plain)


def substitutions(text: str) -> list[str]:
    """最外層 ``$(…)``、`` `…` `` 的內容（照括號配對位置取，內容含右括號也不會切錯）。"""
    spans = [(s, e) for s, e in paren_pairs(text).items() if text[s - 1 : s] == "$"]
    spans += [(m.start(), m.end() - 1) for m in re.finditer("`[^`]*`", text)]
    last = -1  # 依開頭排序，略過包在前一段裡的
    return [text[s + 1 : (last := e)] for s, e in sorted(spans) if s > last]


def paren_pairs(text: str) -> dict[int, int]:
    """每個 ``(`` 的位置對到配對的 ``)``（不看引號；沒配到的不列）."""
    pairs: dict[int, int] = {}
    stack: list[int] = []
    for match in re.finditer(r"[()]", text):
        if match[0] == "(":
            stack.append(match.start())
        elif stack:
            pairs[stack.pop()] = match.start()
    return pairs


def _substitution_end(text: str, i: int, parens: dict[int, int]) -> int:
    """``$(…)``、`` `…` `` 結尾之後的位置；不是子指令或不成對回 -1。"""
    if text[i] == "`":
        return text.find("`", i + 1) + 1 or -1
    return parens.get(i + 1, -2) + 1 if text.startswith("$(", i) else -1


def _redirect_end(text: str, i: int, *, posix: bool) -> int:
    """跳過重導向符號與它的目標（一個詞）；``<(``、``>(`` 只跳符號。引號不成對回 -1。"""
    op = _REDIRECT_OP_RE.match(text, i)
    i = op.end() if op else i + 1
    while text[i : i + 1] in {" ", "\t"}:
        i += 1
    sink: list[str] = []
    while 0 <= i < len(text) and not (text[i] in _SHELL_OPERATORS or text[i].isspace()):
        i = _read_word_part(text, i, sink, posix=posix)
    return i


def _read_word_part(
    text: str, i: int, out: list[str], *, posix: bool, marks: list[str] | None = None
) -> int:
    """讀詞的一段（跳脫字元、單引號、雙引號或一串普通字元），回下一個位置；不成對回 -1。

    ``marks`` 給了就把沒加引號的普通字元另外記一份（萬用字元只在這裡才會展開）。
    """
    char = text[i]
    if posix and char == "\\":
        if i + 1 == len(text):
            return -1
        out.append(text[i + 1])
        return i + 2
    if char == "$" and text[i + 1 : i + 2] in {"'", '"'}:  # bash 的 $'…'、$"…"
        i += 1
        char = text[i]
    if char == "'":
        end = text.find("'", i + 1)
        if end < 0:
            return -1
        out.append(text[i + 1 : end])
        return end + 1
    if char == '"':
        return _read_double_quoted(text, i + 1, out, posix=posix)
    plain = (_SHELL_PLAIN_RE if posix else _WINDOWS_PLAIN_RE).match(text, i)
    out.append(plain.group() if plain else char)
    if marks is not None:
        marks.append(plain.group() if plain else char)
    return plain.end() if plain else i + 1


def _read_double_quoted(text: str, i: int, out: list[str], *, posix: bool) -> int:
    while i < len(text):
        if text[i] == '"':
            return i + 1
        escaped = posix and text[i] == "\\" and text[i + 1 : i + 2] in _DOUBLE_QUOTE_ESCAPES
        if escaped:
            out.append(text[i + 1])
            i += 2
        else:
            run = _DOUBLE_QUOTED_RE.match(text, i)
            out.append(run.group() if run else text[i])
            i = run.end() if run else i + 1
    return -1

"""gitignore 規則：自寫比對，不用 pathspec、不用 ``re`` 比對路徑（讀 git，ADR-0341 PR 1b）.

規則來自代理人寫得到的 ``.gitignore`` 與 ``info/exclude``；``re`` 比對時不放 GIL，特殊寫法能拖住整個
Touka，所以每條規則編成位元表示的 NFA：每個字元幾個整數運算，時間和「規則數 × 路徑長」成正比。

- 語意照 git 的 ``dir.c`` 與 ``wildmatch.c``：``#`` 註解、行尾沒跳脫的空格去掉、``!`` 反轉、結尾
  ``/`` 只比資料夾、沒有 ``/`` 的只比最後一段、有 ``/`` 的相對規則檔所在的資料夾；``*``、``?``、
  ``[...]`` 不跨 ``/``；``**`` 只在規則開頭或斜線後、後面接斜線或結尾時才跨資料夾。最後一條
  比到的算數；近的 ``.gitignore`` 先於遠的、``info/exclude`` 最後。不讀全域 ``core.excludesFile``。
- 上限：每條規則 ``MAX_RULE_CHARS`` 字、``**`` ``MAX_DOUBLE_STARS`` 個；一個 repo ``MAX_RULES`` 條；
  比對工作量（每次比對至少 1，加上走過的字元乘規則大小）``MAX_IGNORE_WORK``。超過任何一項丟
  ``IgnoreLimitError``：呼叫端把這個 repo 的新檔標成「太多規則，不列」。
"""

from __future__ import annotations

import string
from typing import Any

MAX_RULE_CHARS = 1024
MAX_DOUBLE_STARS = 8
MAX_RULES = 10_000
MAX_IGNORE_BYTES = 1024 * 1024  # 一份 .gitignore 或 info/exclude
MAX_IGNORE_WORK = 4_000_000

_SPECIAL = "*?[\\"
_PRINT = string.ascii_letters + string.digits + string.punctuation
_CLASSES = {
    "alnum": string.ascii_letters + string.digits,
    "alpha": string.ascii_letters,
    "blank": " \t",
    "cntrl": "".join(map(chr, range(32))) + "\x7f",
    "digit": string.digits,
    "graph": _PRINT,
    "lower": string.ascii_lowercase,
    "print": _PRINT + " ",
    "punct": string.punctuation,
    "space": " \t\n\r\x0b\x0c",
    "upper": string.ascii_uppercase,
    "xdigit": string.hexdigits,
}

_Set = tuple[int, str, tuple[tuple[str, str], ...], bool]  # （位元, 字元, 範圍, 反轉）


class IgnoreLimitError(Exception):
    """規則太多、太長或比對工作量超過上限."""


class _Meter:
    def __init__(self, limit: int) -> None:
        self.used, self.limit = 0, limit

    def charge(self, amount: int) -> None:
        self.used += amount
        if self.used > self.limit:
            raise IgnoreLimitError


def _bracket(pattern: str, i: int) -> tuple[str, list[tuple[str, str]], bool, int] | None:
    """``[`` 起的字元集（照 wildmatch）：回（字元, 範圍, 反轉, 下一個位置）；寫壞的回 None."""
    i += 1
    negated = i < len(pattern) and pattern[i] in "!^"
    i, chars, ranges, first, prev = i + negated, [], [], True, ""
    while i < len(pattern) and (first or pattern[i] != "]"):
        first, ch = False, pattern[i]
        close = pattern.find("]", i + 2) if pattern.startswith("[:", i) else -1
        if ch == "\\" and i + 1 < len(pattern):
            i, ch = i + 1, pattern[i + 1]
        elif ch == "-" and prev and i + 1 < len(pattern) and pattern[i + 1] != "]":
            ranges.append((prev, pattern[i + 1]))
            i, prev = i + 2, ""
            continue
        elif close > i + 2 and pattern[close - 1] == ":":
            if pattern[i + 2 : close - 1] not in _CLASSES:
                return None
            chars.append(_CLASSES[pattern[i + 2 : close - 1]])
            i, prev = close + 1, ""
            continue
        chars.append(ch)
        i, prev = i + 1, ch
    return ("".join(chars), ranges, negated, i + 1) if i < len(pattern) else None


class _Glob:
    """一條規則的 NFA：第 i 個位元是「正要比第 i 個記號」，最後一個位元是比完."""

    def __init__(self, pattern: str, *, pathname: bool, fold: bool) -> None:
        self.lits: dict[str, int] = {}
        self.sets: list[_Set] = []
        self.one = self.star = self.anyc = self.opt = 0
        self.fold, self.size, self.broken = fold, 0, False
        i = 0
        while i < len(pattern) and not self.broken:
            i = self._token(pattern, i, pathname)
        self.accept = 1 << self.size
        self.cost = 1 + self.size // 64 + sum(1 + len(ranges) for _b, _c, ranges, _n in self.sets)
        self.start = self._close(1)

    def _add(self, kind: str, value: str = "") -> None:
        bit = 1 << self.size
        self.size += 1
        if kind == "lit":
            self.lits[value] = self.lits.get(value, 0) | bit
        else:
            setattr(self, kind, getattr(self, kind) | bit)

    def _stars(self, pattern: str, i: int, pathname: bool) -> int:
        end = i
        while end < len(pattern) and pattern[end] == "*":
            end += 1
        after = pattern[end : end + 1]
        beside = (i == 0 or pattern[i - 1] == "/") and after in {"", "/"}
        special = pathname and end - i > 1 and beside
        if special and after == "/":  # **/：零或多層資料夾，等於 (.*/)?
            self._add("opt"), self._add("anyc"), self._add("lit", "/")
            return end + 1
        self._add("anyc" if special or not pathname else "star")
        return end

    def _token(self, pattern: str, i: int, pathname: bool) -> int:
        ch = pattern[i]
        if ch == "*":
            return self._stars(pattern, i, pathname)
        if ch == "?":
            self._add("one")
            return i + 1
        if ch == "[":
            found = _bracket(pattern, i)
            if found is None:
                self.broken = True
                return len(pattern)
            chars, ranges, negated, nxt = found
            self.sets.append((1 << self.size, chars, tuple(ranges), negated))
            self.size += 1
            return nxt
        if ch == "\\":
            self.broken = i + 1 == len(pattern)  # 結尾的反斜線：git 也比不到
            ch, i = pattern[i + 1 : i + 2], i + 1
        self._add("lit", ch)
        return i + 1

    def _close(self, x: int) -> int:
        while True:
            nxt = x | ((x & (self.star | self.anyc | self.opt)) << 1) | ((x & self.opt) << 3)
            if nxt == x:
                return x
            x = nxt

    def _in_set(self, ch: str, chars: str, ranges: tuple[tuple[str, str], ...]) -> bool:
        options = (ch, ch.upper(), ch.lower()) if self.fold else (ch,)
        return any(c in chars or any(lo <= c <= hi for lo, hi in ranges) for c in options)

    def _consume(self, ch: str) -> int:
        bits = self.lits.get(ch, 0)
        if ch == "/":
            return bits
        bits |= self.one
        for bit, chars, ranges, negated in self.sets:
            bits |= bit if self._in_set(ch, chars, ranges) != negated else 0
        return bits

    def match(self, text: str, meter: _Meter) -> bool:
        if self.broken:
            return False
        x = self.start
        for ch in text:
            meter.charge(self.cost)
            stay = self.anyc if ch == "/" else self.anyc | self.star
            x = self._close(((x & self._consume(ch)) << 1) | (x & stay))
            if not x:
                return False
        return bool(x & self.accept)


class _Rule:
    def __init__(self, line: str, fold: bool) -> None:
        self.negative = line.startswith("!")
        line = line[self.negative :]
        self.must_dir = line.endswith("/")
        line = line.removesuffix("/")
        self.basename = "/" not in line
        line = line if self.basename else line.removeprefix("/")
        line = line.lower() if fold else line
        self.exact = None if any(ch in _SPECIAL for ch in line) else line
        tail = line[1:]
        plain_tail = line.startswith("*") and not any(c in _SPECIAL for c in tail)
        self.suffix = tail if plain_tail and self.basename else None
        self.glob = _Glob(line, pathname=not self.basename, fold=fold)

    def matches(self, text: str, meter: _Meter) -> bool:
        meter.charge(1)
        if self.exact is not None:
            return text == self.exact
        if self.suffix is not None:
            return text.endswith(self.suffix)
        return self.glob.match(text, meter)


def _trim(line: str) -> str:
    """去掉行尾沒跳脫的空格（只有空格，tab 不算；照 git 的 trim_trailing_spaces）."""
    last_space, i = None, 0
    while i < len(line):
        if line[i] == " ":
            last_space = i if last_space is None else last_space
        else:
            i += line[i] == "\\"
            last_space = None
        i += 1
    return line if last_space is None else line[:last_space]


class Ignores:
    """一個 repo 的忽略規則：``add`` 每份規則檔，``ignored`` 判斷一個路徑（段落）."""

    def __init__(self, *, ignorecase: bool, max_work: int = MAX_IGNORE_WORK) -> None:
        self._fold = ignorecase
        self._dirs: dict[tuple[str, ...], list[_Rule]] = {}
        self._exclude: list[_Rule] = []
        self._count = 0
        self._meter = _Meter(max_work)

    def add(self, base: tuple[str, ...] | None, data: bytes, check: Any = None) -> None:
        """``base`` 是規則檔的資料夾（None 是 ``info/exclude``）；``check`` 是呼叫端的時限檢查."""
        rules = self._exclude if base is None else self._dirs.setdefault(base, [])
        text = data.decode("utf-8", "replace").removeprefix("﻿")
        work = 0
        for raw in text.split("\n"):
            work += len(raw) + 1024  # 一行至少算 1 KiB：64 行或 64 KiB 查一次
            if check is not None and work >= 64 * 1024:
                check()
                work = 0
            line = _trim(raw.removesuffix("\r"))
            if not line or line.startswith("#"):
                continue
            self._count += 1
            if len(line) > MAX_RULE_CHARS or line.count("**") > MAX_DOUBLE_STARS:
                raise IgnoreLimitError
            if self._count > MAX_RULES:
                raise IgnoreLimitError
            if line.removeprefix("!").removesuffix("/").removeprefix("/"):
                rules.append(_Rule(line, self._fold))

    def ignored(self, parts: tuple[str, ...], is_dir: bool) -> bool:
        """``parts``（相對專案根）是不是被忽略；上層資料夾的判斷由呼叫端走訪時負責."""
        name = parts[-1].lower() if self._fold else parts[-1]
        for depth in range(len(parts) - 1, -2, -1):
            rules = self._exclude if depth < 0 else self._dirs.get(parts[:depth])
            if not rules:
                continue
            path = "/".join(parts[max(depth, 0) :])
            path = path.lower() if self._fold else path
            for rule in reversed(rules):
                if rule.must_dir and not is_dir:
                    continue
                if rule.matches(name if rule.basename else path, self._meter):
                    return not rule.negative
        return False

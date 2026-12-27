"""檔案搜尋的比對、翻頁與排版（ADR-0363）；走訪和讀檔由 ``core_file_ops`` 給.

規則式由模型寫。``regex`` 套件的比對可以設時間上限，但有些樣式它自己擋不住，先在這裡拒絕：
展開後太大（編譯時就把重複的部分複製好，會卡死、吃光記憶體，或讓整個行程結束）、遞迴（會吃光
記憶體）。``(?x)``、``(?V1)``、``(?f)`` 也拒絕：前兩個讓大小算不準，``(?f)`` 會把一個字元集合展開
成很多份。比對中的記憶體會隨時間長，所以一行能用的時間比一個檔短。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

import regex

from memory_server.tools.file_op_args import as_flag, refuse, whole_number
from memory_server.tools.file_text import FileText, is_binary
from memory_server.utils.no_follow import rglob_match

if TYPE_CHECKING:
    import threading
    from collections.abc import Callable, Iterable, Iterator, Sequence

    type _Reader = Callable[[str, int], bytes]

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_CONTEXT = 5
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_PATTERN_CHARS = 1000
MAX_EXPANDED_CHARS = 50_000
MAX_LINE_CHARS = 20_000  # 規則式只比每一行的開頭這麼多
LINE_SECONDS = 0.25
FILE_SECONDS = 1.0
SEARCH_SECONDS = 20.0
# 給模型的工具結果超過 40,000 字會砍掉中間（tool_result_cap），所以快滿時先停、請它翻頁
MAX_OUTPUT_CHARS = 30_000
_HIT_CHARS = 150
_CONTEXT_CHARS = 200

_SKIPPED_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".tar", ".gz",
    ".mp3", ".mp4", ".pyc", ".sqlite3", ".db",
})  # fmt: skip

_ESCAPED = regex.compile(r"\\.", regex.DOTALL)
_COPIES = regex.compile(r"\+|\{[^{}]*\}")
_RECURSION = regex.compile(r"\(\?(?:R|&|P>|[+-]?\d)")
_UNSUPPORTED_FLAGS = regex.compile(r"\(\?[a-zA-Z01]*(?:x|f|V1)")


@dataclass(frozen=True)
class Window:
    """要第幾筆到第幾筆."""

    limit: int
    offset: int

    @classmethod
    def of(cls, limit: object, offset: object) -> Window:
        """檢查模型給的數字."""
        return cls(whole_number("limit", limit, 1, MAX_LIMIT), whole_number("offset", offset, 0))


def _expanded_chars(bare: str) -> int:
    """編譯後大小的上界.

    ``x+`` 和 ``x{n}`` 會把 x 複製幾份。接在群組（或另一個次數）後面的會一層乘一層；其他的只複製
    一個字元，取最大的就夠。
    """
    single = nested = 1
    for found in _COPIES.finditer(bare):
        copies = 1 + max(map(int, regex.findall(r"\d+", found[0])), default=1)
        if bare[max(0, found.start() - 1) : found.start()] in ")}?*+":
            nested *= copies
        else:
            single = max(single, copies)
    return len(bare) * single * nested


def _check_pattern(pattern: str) -> None:
    """拒絕跑起來沒有上限的規則式（跳脫的字元先換成一般字元再看）."""
    if len(pattern) > MAX_PATTERN_CHARS:
        refuse(f"The pattern is too long (the limit is {MAX_PATTERN_CHARS} characters).")
    bare = _ESCAPED.sub("a", pattern)
    if _RECURSION.search(bare):
        refuse("The pattern uses recursion, which is not supported.")
    if _UNSUPPORTED_FLAGS.search(bare):
        refuse("The flags (?x), (?f) and (?V1) are not supported.")
    if _expanded_chars(bare) > MAX_EXPANDED_CHARS:
        refuse(
            "The repeats in the pattern multiply to too much.",
            hint="Use * instead of large {n} counts or + on nested groups.",
        )


class Matcher:
    """一行裡第一個符合的位置；沒有是 -1."""

    def __init__(self, query: str, *, is_regex: bool, case_sensitive: bool) -> None:
        """``is_regex`` 沒開時照字面找."""
        if not query:
            refuse("'query' is empty.")
        self.is_regex = is_regex
        self._fold = not case_sensitive
        self._text = query if case_sensitive else query.lower()
        if is_regex:
            _check_pattern(query)
            try:
                flags = 0 if case_sensitive else regex.IGNORECASE
                self._regex = regex.compile(query, flags, cache_pattern=False)
            except (regex.error, ValueError, KeyError, OverflowError, RecursionError) as exc:
                refuse(f"The query is not a valid regular expression: {exc}")

    def find(self, line: str, seconds: float) -> int:
        """規則式超過 ``seconds`` 或 ``LINE_SECONDS`` 秒丟 ``TimeoutError``."""
        if not self.is_regex:
            return (line.lower() if self._fold else line).find(self._text)
        found = self._regex.search(line[:MAX_LINE_CHARS], timeout=min(seconds, LINE_SECONDS))
        return found.start() if found else -1


def _hit_text(line: str, pos: int, *, keep_indent: bool) -> str:
    lead = 0 if keep_indent else len(line) - len(line.lstrip())
    text = line.rstrip() if keep_indent else line.strip()
    if len(text) <= _HIT_CHARS:
        return text
    start = max(0, pos - lead - 50)
    return f"... {text[start : start + _HIT_CHARS]} ..."


def _context_text(line: str) -> str:
    text = line.rstrip()
    return text if len(text) <= _CONTEXT_CHARS else f"{text[:_CONTEXT_CHARS]} ..."


@dataclass
class _Page:
    """這一頁的結果."""

    window: Window
    context: int = 0
    skipped: int = 0  # offset 之前略過了幾筆
    shown: int = 0
    chars: int = 0
    more: bool = False  # 後面還有
    rows: list[str] = field(default_factory=list)

    @property
    def wanted(self) -> int:
        """還要找幾筆才知道這一頁夠不夠、後面還有沒有."""
        return (self.window.offset - self.skipped) + (self.window.limit - self.shown) + 1

    def _put(self, row: str) -> None:
        self.rows.append(row)
        self.chars += len(row) + 1

    def take(self) -> bool:
        """輪到下一筆：要放進這一頁才回 True；放不下時記下後面還有."""
        if self.skipped < self.window.offset:
            self.skipped += 1
            return False
        if self.shown >= self.window.limit or self.chars >= MAX_OUTPUT_CHARS:
            self.more = True
            return False
        self.shown += 1
        return True

    def add_hits(self, rel: str, lines: Sequence[str], hits: Sequence[tuple[int, int]]) -> None:
        """放進一個檔的命中；前後文重疊的併在一起，不相連的用 ``--`` 隔開.

        別頁的命中落在前後文裡時照前後文印，才不會算兩次。
        """
        last = -1  # 這個檔印到第幾行
        for number, pos in hits:
            if not self.take():
                if self.more:
                    return
                continue
            text = _hit_text(lines[number], pos, keep_indent=self.context > 0)
            hit = f"{rel}:{number + 1}: {text}"
            start = max(0, number - self.context)
            if number <= last:  # 剛才當成前一筆的後文印過了
                self.rows[number - last - 1] = hit
            if self.context and self.rows and (last < 0 or start > last + 1):
                self._put("--")
            for i in range(max(start, last + 1), min(len(lines), number + self.context + 1)):
                self._put(hit if i == number else f"{rel}-{i + 1}- {_context_text(lines[i])}")
                last = i

    def add_file(self, row: str) -> None:
        """放進一個符合的檔案."""
        if self.take():
            self._put(row)

    def render(self, what: str, nothing: str, notes: Sequence[str]) -> str:
        """整份結果：開頭說有幾筆、從哪裡接著看，結尾說略過了什麼."""
        first = self.window.offset
        if not self.shown:
            head = nothing if not first else f"No more {what} after the first {self.skipped}."
        elif self.more or first:
            end = first + self.shown
            following = f"; for more, use offset={end}" if self.more else ""
            plus = "+" if self.more else ""
            head = f"Found {end}{plus} {what} (showing {first + 1}-{end}{following}):"
        else:
            head = f"Found {self.shown} {what}:"
        return "\n".join([head, *self.rows, *(f"({note})" for note in notes)])


@dataclass
class _Skipped:
    """沒看的部分：都要在結果裡說出來."""

    too_big: int = 0
    unreadable: int = 0
    long_lines: int = 0
    slow: list[str] = field(default_factory=list)
    out_of_time: bool = False

    def notes(self) -> list[str]:
        """給模型看的說明，一項一句."""
        notes = []
        if self.too_big:
            plural = "" if self.too_big == 1 else "s"
            limit = f"{MAX_FILE_BYTES / 1024 / 1024:g} MB"
            notes.append(f"Skipped {self.too_big} file{plural} over {limit}.")
        if self.unreadable:
            notes.append(f"Could not read {self.unreadable} file(s).")
        if self.long_lines:
            notes.append(
                f"{self.long_lines} very long line(s): only the first {MAX_LINE_CHARS} "
                "characters were matched."
            )
        if self.out_of_time:
            notes.append(
                f"Stopped after {SEARCH_SECONDS:g} seconds without looking at every file; "
                "narrow it with path."
            )
        if self.slow:
            names = ", ".join(self.slow[:5]) + (", ..." if len(self.slow) > 5 else "")
            notes.append(f"The pattern is too slow, so part of these was not searched: {names}")
        return notes


def _while_allowed(
    files: Iterable[tuple[str, int]], stop: threading.Event, skipped: _Skipped
) -> Iterator[tuple[str, int]]:
    """一個一個給，到沒有人在等了（``stop``）或整次的時間用完為止."""
    end = time.monotonic() + SEARCH_SECONDS
    for item in files:
        if stop.is_set():
            return
        if time.monotonic() >= end:
            skipped.out_of_time = True
            return
        yield item


@dataclass
class Grep:
    """一次內容搜尋."""

    query: str
    matcher: Matcher
    window: Window
    context: int
    glob: str
    skipped: _Skipped = field(default_factory=_Skipped)

    @classmethod
    def of(cls, query: object, options: dict[str, Any]) -> Grep:
        """檢查模型給的參數."""
        text = str(query or "")
        return cls(
            text,
            Matcher(
                text,
                is_regex=as_flag(options.get("regex")),
                case_sensitive=as_flag(options.get("case_sensitive")),
            ),
            Window.of(options.get("limit", DEFAULT_LIMIT), options.get("offset", 0)),
            whole_number("context", options.get("context", 0), 0, MAX_CONTEXT),
            str(options.get("glob") or ""),
        )

    def _wants(self, rel: str) -> bool:
        if PurePosixPath(rel).suffix.lower() in _SKIPPED_SUFFIXES:
            return False
        return not self.glob or rglob_match(rel, self.glob)

    def _lines(self, read: _Reader, rel: str, size: int) -> list[str]:
        """一個檔的每一行；二進位檔是空的，太大、讀不到的記下來."""
        if size > MAX_FILE_BYTES:
            self.skipped.too_big += 1
            return []
        try:
            raw = read(rel, MAX_FILE_BYTES)
        except Exception:
            logger.debug("Could not read %s during grep", rel)
            self.skipped.unreadable += 1
            return []
        return [] if is_binary(raw) else FileText.decode(raw).shown.splitlines()

    def _hits(self, rel: str, lines: Sequence[str], wanted: int) -> list[tuple[int, int]]:
        """命中的（第幾行, 位置），最多 ``wanted`` 筆；這個檔花太久時記下來、交出已經找到的."""
        hits: list[tuple[int, int]] = []
        end = time.monotonic() + FILE_SECONDS
        for number, line in enumerate(lines):
            left = end - time.monotonic()
            try:
                pos = self.matcher.find(line, left) if left > 0 else None
            except (TimeoutError, MemoryError):
                pos = None
            if pos is None:
                self.skipped.slow.append(rel)
                break
            if pos >= 0:
                hits.append((number, pos))
                if len(hits) >= wanted:
                    break
        return hits

    def run(
        self, files: Iterable[tuple[str, int]], read: _Reader, stop: threading.Event
    ) -> str:
        """照順序看每個檔；``read(路徑, 最多幾個位元組)``。``stop`` 設了就停（沒有人在等了）."""
        page = _Page(self.window, self.context)
        for rel, size in _while_allowed(files, stop, self.skipped):
            if self._wants(rel):
                lines = self._lines(read, rel, size)
                if self.matcher.is_regex:
                    self.skipped.long_lines += sum(len(line) > MAX_LINE_CHARS for line in lines)
                page.add_hits(rel, lines, self._hits(rel, lines, page.wanted))
            if page.more:  # 在拿下一個檔之前停：不先走完整棵樹
                break
        nothing = f"No occurrences of '{self.query}' found."
        return page.render("occurrences", nothing, self.skipped.notes())


def run_find(
    pattern: str, window: Window, files: Iterable[tuple[str, int]], stop: threading.Event
) -> str:
    """照檔名找."""
    page, skipped = _Page(window), _Skipped()
    for rel, size in _while_allowed(files, stop, skipped):
        if rglob_match(rel, pattern):
            page.add_file(f"- {rel} ({size} bytes)")
        if page.more:
            break
    return page.render("files", f"No files found matching '{pattern}'.", skipped.notes())

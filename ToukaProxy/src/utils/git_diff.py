"""兩份文字逐行比對（讀 git，ADR-0341 PR 1b）：Myers，編輯距離有上限，輸出 git 樣式的 hunk.

內容是代理人寫得到的；比對全在 Python、時間和「行數 × 編輯距離」成正比：兩邊都要 ≤
``MAX_DIFF_BYTES`` 且 ≤ ``MAX_DIFF_LINES`` 行，編輯距離 ≤ ``MAX_EDIT_DISTANCE``，否則回 None
（呼叫端只給「太大」）。開頭 8,000 位元組有 NUL 的算二進位（和 git 一樣）。行數照 git 的
``--numstat``（最後一行沒有換行也算一行，只差換行也算改了）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

MAX_DIFF_BYTES = 256 * 1024
MAX_DIFF_LINES = 2000
MAX_EDIT_DISTANCE = 1000
CONTEXT_LINES = 3
NO_NEWLINE = "\\ No newline at end of file"
_BINARY_PROBE = 8000


@dataclass(frozen=True)
class TextDiff:
    """``lines`` 是 hunk 標頭與 `` ``／``-``／``+`` 開頭的行（不含換行），最多 ``max_lines`` 行."""

    additions: int
    deletions: int
    lines: tuple[str, ...]
    truncated: bool


def is_binary(data: bytes) -> bool:
    """開頭 8,000 位元組有 NUL（git 的 buffer_is_binary）."""
    return b"\0" in data[:_BINARY_PROBE]


def _split(data: bytes) -> list[bytes]:
    """只照換行分行（CR 留在行裡，和 git 一樣），保留換行."""
    lines = data.split(b"\n")
    return [line + b"\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])


def _myers(a: list[bytes], b: list[bytes], check: Callable[[], None] | None) -> list[str] | None:
    """最短編輯（``=``、``-``、``+`` 依序）；距離超過上限回 None."""
    n, m = len(a), len(b)
    limit = min(MAX_EDIT_DISTANCE, n + m)
    off = limit + 1
    v, trace = [0] * (2 * off + 1), []
    for d in range(limit + 1):
        if check is not None:
            check()
        trace.append(v[off - d - 1 : off + d + 2])
        for k in range(-d, d + 1, 2):
            down = k == -d or (k != d and v[off + k - 1] < v[off + k + 1])
            x = v[off + k + 1] if down else v[off + k - 1] + 1
            y = x - k
            while x < n and y < m and a[x] == b[y]:
                x, y = x + 1, y + 1
            v[off + k] = x
            if x >= n and y >= m:
                return _backtrack(trace, n, m)
    return None


def _backtrack(trace: list[list[int]], x: int, y: int) -> list[str]:
    ops: list[str] = []
    for d in range(len(trace) - 1, -1, -1):
        row, k = trace[d], x - y
        down = k == -d or (k != d and row[k - 1 + d + 1] < row[k + 1 + d + 1])
        prev_k = k + 1 if down else k - 1
        prev_x = row[prev_k + d + 1]
        prev_y = prev_x - prev_k
        ops.extend("=" * min(x - prev_x, y - prev_y))
        if d:
            ops.append("+" if down else "-")
        x, y = prev_x, prev_y
    ops.reverse()
    return ops


def _range(start: int, count: int) -> str:
    first = start + 1 if count else start
    return str(first) if count == 1 else f"{first},{count}"


def _text(line: bytes) -> str:
    return line.removesuffix(b"\n").decode("utf-8", "replace")


def _hunks(ops: list[str], a: list[bytes], b: list[bytes]) -> list[str]:
    """排成 git 樣式：前後各 ``CONTEXT_LINES`` 行，間隔不到兩倍的合成一塊."""
    places, i, j = [], 0, 0
    for op in ops:
        places.append((op, i, j))
        i, j = i + (op != "+"), j + (op != "-")
    changed = [n for n, (op, _i, _j) in enumerate(places) if op != "="]
    out: list[str] = []
    at = 0
    while at < len(changed):
        start = end = changed[at]
        while at < len(changed) and changed[at] - end - 1 <= 2 * CONTEXT_LINES:
            end, at = changed[at], at + 1
        block = places[max(start - CONTEXT_LINES, 0) : end + CONTEXT_LINES + 1]
        olds = sum(op != "+" for op, _i, _j in block)
        news = sum(op != "-" for op, _i, _j in block)
        out.append(f"@@ -{_range(block[0][1], olds)} +{_range(block[0][2], news)} @@")
        for op, oi, nj in block:
            line = b[nj] if op == "+" else a[oi]
            out.append({"=": " ", "-": "-", "+": "+"}[op] + _text(line))
            if not line.endswith(b"\n"):
                out.append(NO_NEWLINE)
    return out


def text_diff(
    old: bytes,
    new: bytes,
    *,
    max_lines: int = MAX_DIFF_LINES,
    check: Callable[[], None] | None = None,
) -> TextDiff | None:
    """逐行比對；任一邊太大、二進位或編輯距離超過上限回 None；``check`` 每輪呼叫（時限）."""
    if max(len(old), len(new)) > MAX_DIFF_BYTES or is_binary(old) or is_binary(new):
        return None
    a, b = _split(old), _split(new)
    if max(len(a), len(b)) > MAX_DIFF_LINES:
        return None
    head = 0
    while head < min(len(a), len(b)) and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < min(len(a), len(b)) - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    olds, news = a[head : len(a) - tail], b[head : len(b) - tail]
    # 只有刪除或只有新增（含新檔、刪檔）不用找：距離超過上限也有行數
    middle = _myers(olds, news, check) if olds and news else ["-"] * len(olds) + ["+"] * len(news)
    if middle is None:
        return None
    ops = ["="] * head + middle + ["="] * tail
    lines = _hunks(ops, a, b)
    shown, cut = tuple(lines[:max_lines]), len(lines) > max_lines
    return TextDiff(ops.count("+"), ops.count("-"), shown, cut)

"""指令輸出的緩衝與即時輸出的合併（ADR-0363 第 2 節；純邏輯，禁令 18）.

- ``CommandOutput``：指令可以跑 8 小時，輸出不能全留在記憶體。只留開頭 1 MB 與結尾 4 MB（測試摘要
  通常在最後），中間只記省略了多少；前景、背景、舊核准通道與存檔共用這一份。
- ``LiveOutput``：畫面上的即時輸出照時間合併送，最快每 0.5 秒一次、每次最多最後 8 KB。每一行送一個
  事件的話，話多的指令會把一則回覆的片段數用完（``STREAM_BUFFER_MAX_CHUNKS``）。
"""

from __future__ import annotations

from collections import deque
from typing import Final

MAX_SAVED_OUTPUT_BYTES: Final = 5 * 1024 * 1024  # 一條指令最多留這麼多輸出（存檔的上限也是它）
SAVED_HEAD_BYTES: Final = 1024 * 1024  # 超過時保留的開頭；其餘留給結尾
LIVE_INTERVAL_SECONDS: Final = 0.5
LIVE_MAX_CHARS: Final = 8 * 1024
TRUNCATED: Final = "…(truncated)…\n"
OMITTED_NOTE: Final = "\n…[{omitted} bytes omitted]…\n"
SKIPPED_NOTE: Final = "…({skipped} characters skipped)…\n"
_MAX_CHAR_BYTES: Final = 4
_PIECE_BYTES: Final = 64 * 1024  # 結尾併成這麼大一段：一次只來一個字的輸出，不會留下幾百萬個小物件


def _char_start(data: bytes, index: int) -> int:
    """往後找到 UTF-8 字元的開頭（略過接續位元組）."""
    while index < len(data) and data[index] & 0xC0 == 0x80:
        index += 1
    return index


def _char_end(data: bytes, index: int) -> int:
    """往前退到 UTF-8 字元的開頭，讓 ``data[:index]`` 不會切開字元."""
    while 0 < index < len(data) and data[index] & 0xC0 == 0x80:
        index -= 1
    return index


class CommandOutput:
    """一條指令到目前為止的輸出：頭、尾與總位元組數."""

    def __init__(self, text: str = "") -> None:
        self._head = bytearray()
        self._tail: deque[bytearray] = deque()
        self._tail_bytes = 0
        self.total_bytes = 0
        self.append(text)

    def append(self, text: str) -> None:
        """接上一段；超過上限時丟掉中間的."""
        data = text.encode("utf-8", errors="replace")
        self.total_bytes += len(data)
        if not self._tail:
            cut = _char_end(data, min(len(data), SAVED_HEAD_BYTES - len(self._head)))
            self._head += data[:cut]
            data = data[cut:]
        if not data:
            return
        limit = self._tail_limit()
        # 一次就超過的只留結尾；切到一半的字元在 ``body`` 去掉
        data = data[-(limit + _MAX_CHAR_BYTES) :]
        if not self._tail or len(self._tail[-1]) >= _PIECE_BYTES:
            self._tail.append(bytearray())
        self._tail[-1] += data
        self._tail_bytes += len(data)
        while self._tail_bytes - len(self._tail[0]) >= limit:
            self._tail_bytes -= len(self._tail.popleft())

    def _tail_limit(self) -> int:
        return MAX_SAVED_OUTPUT_BYTES - len(self._head)

    def body(self) -> tuple[bytes, int]:
        """（內容, 省略的位元組數）；有省略時中間註明多少."""
        head, tail = bytes(self._head), b"".join(self._tail)
        tail = tail[_char_start(tail, max(0, len(tail) - self._tail_limit())) :]
        omitted = self.total_bytes - len(head) - len(tail)
        marker = OMITTED_NOTE.format(omitted=omitted).encode() if omitted else b""
        return head + marker + tail, omitted

    def text(self) -> str:
        """``body`` 的文字."""
        return self.body()[0].decode("utf-8", errors="replace")

    def tail(self, limit: int) -> str:
        """最後 ``limit`` 個字；前面有省略時標出來."""
        text = self.text()
        return text if len(text) <= limit else TRUNCATED + text[-limit:]


class LiveOutput:
    """還沒送到畫面的輸出；時間由呼叫端給（事件迴圈的時鐘）."""

    def __init__(self) -> None:
        self._text = ""
        self._added = 0
        self._sent_at: float | None = None

    def add(self, text: str) -> None:
        """收下一段；只留最後 ``LIVE_MAX_CHARS`` 個字."""
        self._added += len(text)
        self._text = (self._text + text)[-LIVE_MAX_CHARS:]

    def due_in(self, now: float) -> float | None:
        """還要多久才能送；沒有東西要送回 None."""
        if not self._added:
            return None
        if self._sent_at is None:
            return 0.0
        return max(0.0, self._sent_at + LIVE_INTERVAL_SECONDS - now)

    def take(self, now: float) -> str:
        """取出要送的；略過的部分寫明多少."""
        skipped, text = self._added - len(self._text), self._text
        self._text, self._added, self._sent_at = "", 0, now
        return SKIPPED_NOTE.format(skipped=skipped) + text if skipped else text

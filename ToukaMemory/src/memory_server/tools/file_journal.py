"""檔案動詞的帳本（ADR-0363）：這段對話看過檔案的哪個版本、最近一次改動可以怎麼復原.

只在記憶體裡（重啟就清，不留備份檔）。由檔案動詞建立、交給引擎；引擎讀檔、比對、寫檔、記帳
中間不讓出控制權，同一則回覆裡同時跑的動作不會互相蓋掉，也不會記錯順序。
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Hashable

MAX_SEEN = 4096
MAX_UNDO = 200
MAX_UNDO_CHARS = 20_000_000


def digest(raw: bytes) -> bytes:
    """帳本用來認版本的摘要."""
    return hashlib.sha256(raw).digest()


@dataclass(frozen=True)
class FileChange:
    """一次成功的改動：改之前與之後整個檔案的文字（換行照原文）、改在第幾行、改了幾處."""

    before: str
    after: str
    line: int
    places: int = 1


@dataclass
class JournalStore:
    """全部對話的帳；鍵是（對話, 檔案），檔案是引擎解析後的路徑，同一個檔只有一個鍵."""

    seen: OrderedDict[Hashable, bytes] = field(default_factory=OrderedDict)
    undo: OrderedDict[Hashable, tuple[str, bytes]] = field(default_factory=OrderedDict)

    def clear(self) -> None:
        """全部忘掉（測試隔離用）."""
        self.seen.clear()
        self.undo.clear()


class FileJournal:
    """一段對話的帳本；每次呼叫檔案動詞建一個，帳在共用的 ``JournalStore``."""

    def __init__(self, store: JournalStore, conversation: Hashable) -> None:
        """``conversation`` 相同才算同一段對話."""
        self._store = store
        self._conversation = conversation
        self.change: FileChange | None = None  # 這次呼叫改了什麼（給預覽用）

    def _key(self, target: Hashable) -> Hashable:
        return (self._conversation, target)

    def _note_seen(self, target: Hashable, version: bytes) -> None:
        seen = self._store.seen
        seen[self._key(target)] = version
        seen.move_to_end(self._key(target))
        while len(seen) > MAX_SEEN:
            seen.popitem(last=False)

    def saw(self, target: Hashable, version: bytes) -> None:
        """讀過這個檔的這一版（``digest``；只讀一段也算整個檔）."""
        self._note_seen(target, version)

    def changed_elsewhere(self, target: Hashable, raw: bytes) -> bool:
        """這段對話看過這個檔，而現在的內容不是看過的那一版；沒看過不算."""
        known = self._store.seen.get(self._key(target))
        return known is not None and known != digest(raw)

    def wrote(
        self, target: Hashable, before: bytes | None, after: str, *, whole: bool = False
    ) -> None:
        """寫好了.

        ``whole`` 是整個內容都由這段對話決定（覆寫）。只改一部分時，如果改之前就有它沒看過的變動，
        照舊當成沒看過：否則下一次覆寫會把那些變動蓋掉。
        """
        if whole or before is None or not self.changed_elsewhere(target, before):
            self._note_seen(target, digest(after.encode("utf-8")))

    def changed(self, target: Hashable, raw: bytes, change: FileChange) -> None:
        """改了一部分（edit、insert）：同 ``wrote``，另外留一份可以復原的."""
        self.wrote(target, raw, change.after)
        self.change = change
        undo = self._store.undo
        undo.pop(self._key(target), None)
        if len(change.before) > MAX_UNDO_CHARS:  # 放不下：別把其他檔的都擠掉
            return
        undo[self._key(target)] = (change.before, digest(change.after.encode("utf-8")))
        while len(undo) > MAX_UNDO or sum(len(b) for b, _ in undo.values()) > MAX_UNDO_CHARS:
            undo.popitem(last=False)

    def undoable(self, target: Hashable) -> str | None:
        """最近一次改動之前的整個內容；這段對話沒改過這個檔是 None."""
        entry = self._store.undo.get(self._key(target))
        return entry[0] if entry else None

    def changed_since_edit(self, target: Hashable, raw: bytes) -> bool:
        """最近一次改動之後檔案又變了：現在復原會蓋掉後來的變動."""
        entry = self._store.undo.get(self._key(target))
        return entry is None or entry[1] != digest(raw)

    def undone(self, target: Hashable, before: bytes, after: str) -> None:
        """復原好了（只能復原一次）；回到的那一版有沒看過的變動時，照舊當成沒看過."""
        self._store.undo.pop(self._key(target), None)
        self.wrote(target, before, after)

    def forget(self, target: Hashable) -> None:
        """檔案刪掉了."""
        self._store.seen.pop(self._key(target), None)
        self._store.undo.pop(self._key(target), None)


def as_journal(value: Any) -> FileJournal | None:
    """只認系統建的帳本；模型在參數裡塞同名的鍵不算."""
    return value if isinstance(value, FileJournal) else None

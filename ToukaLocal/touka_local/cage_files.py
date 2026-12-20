"""籠子裡的程式還在跑的時候看它的資料夾（ADR-0353 PR 4e）：``executable_scan`` 用的唯讀檔案操作。

每一項都用自己的把手開、不跟隨連結，從把手問它真的在哪裡、讀它的內容。走到一半被換成連結的話，問到
的位置就不一樣，當成連結；看一項不用等別的程式放手，也准別人同時讀、寫、刪。
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Final

from touka_local.cage_folder import (
    LOOK,
    NAME_SURROGATE,
    READ,
    given_to_others,
    permission_table,
)
from touka_local.errors import InUse
from touka_local.executable_scan import scan_folder
from touka_local.fsops import EntryInfo, digest_of_parts

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from touka_local.cage_folder import CageApi, Item, Table
    from touka_local.cages import Cage
    from touka_local.executable_scan import ScanResult

# 別人占著不准讀：隔一下再試幾次，整次檢查合計最多等這麼久
_HELD_SECONDS: Final = 0.2
_HELD_TRIES: Final = 3
_WAIT_SECONDS: Final = 10.0


class CageFiles:
    """一次檢查用一個。``opened`` 是這個籠子能用時該有的權限。"""

    def __init__(
        self, api: CageApi, opened: Table, *, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        self._api, self._table, self._sleep = api, opened, sleep
        self._waits = round(_WAIT_SECONDS / _HELD_SECONDS)

    def lstat(self, path: str) -> EntryInfo | None:
        """一項的狀態；改名、刪除的那一瞬間也會像連結，所以叫的人不能一次就算數。"""
        try:
            with self._api.open_item(path, LOOK) as item:
                linked = bool(item.tag & NAME_SURROGATE) or item.final != path
                return EntryInfo(item.is_dir, item.size, item.mtime_ns, linked, is_hidden=False)
        except FileNotFoundError:
            return None

    def children(self, path: str) -> list[str]:
        """資料夾裡的名稱。"""
        return self._api.children(path)

    def read(self, path: str, limit: int) -> bytes:
        """讀檔案開頭。"""
        return self._reading(path, lambda item: item.read(limit))

    def digest(self, path: str, size: int, beat: Callable[[], None]) -> str:
        """開頭這麼多的 SHA-256。"""
        return self._reading(path, lambda item: digest_of_parts(item.read, size, beat))

    def opened(self, path: str) -> str:
        """開放給使用者、系統、這個籠子以外的人時，回它的權限；沒有是空的。"""
        with self._api.open_item(path, LOOK) as item:
            text = item.permissions()
        return text if given_to_others(text, self._table) else ""

    def _reading[T](self, path: str, work: Callable[[Item], T]) -> T:
        tries = _HELD_TRIES
        while True:
            try:
                with self._api.open_item(path, READ) as item:
                    return work(item)
            except InUse:
                if not tries or not self._waits:
                    raise
            tries -= 1
            self._waits -= 1
            self._sleep(_HELD_SECONDS)


def look_inside(
    api: CageApi,
    user: str,
    cage: Cage,
    *,
    pathext: Sequence[str],
    cancelled: Callable[[], bool],
) -> ScanResult:
    """把一個籠子的資料夾看一遍。"""
    files = CageFiles(api, permission_table(user, cage.name, api.canonical))
    with api.open_item(cage.path, LOOK) as root:
        # 磁碟上的寫法：每一項都拿真的位置來比
        folder = root.final
    return scan_folder(
        folder,
        fs=files,
        clock=time.monotonic,
        pathext=pathext,
        cancelled=cancelled,
        opened=files.opened,
    )

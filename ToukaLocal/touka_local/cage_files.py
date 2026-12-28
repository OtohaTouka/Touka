"""籠子裡的程式還在跑的時候看它的資料夾（ADR-0353 PR 4e）：唯讀，准別人同時讀、寫、刪。

- ``CageFiles``：定期檢查（``executable_scan``）用。每一項都用自己的把手開、不跟隨連結，從把手問它
  真的在哪裡、讀它的內容。走到一半被換成連結的話，問到的位置就不一樣，當成連結。資料夾裡的名稱照路徑
  列，每一項再各自核對。
- ``CageView``：靈魂直接看用（決定 6 的修訂）。看到的會交出去，所以更嚴：從根目錄往下開，
  不走過連結。
"""

from __future__ import annotations

import time
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING, Any, Final

from touka_local.cage_folder import (
    LOOK,
    NAME_SURROGATE,
    PEEK,
    READ,
    given_to_others,
    permission_table,
)
from touka_local.cages import same_folder
from touka_local.errors import InUse, Linked, Refused
from touka_local.executable_scan import MAX_EXEC_SCAN_ENTRIES, scan_folder
from touka_local.fsops import PLACEHOLDER_ATTRIBUTES, EntryInfo, digest_of_parts
from touka_local.paths import parts_of

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from touka_local.cage_folder import CageApi, Item, Table
    from touka_local.cages import Cage
    from touka_local.executable_scan import ScanResult

# 別人占著不准讀：隔一下再試幾次；一次檢查、靈魂看一次，合計各最多等這麼久
_HELD_SECONDS: Final = 0.2
_HELD_TRIES: Final = 3
_WAIT_SECONDS: Final = 10.0
_VIEW_WAIT_SECONDS: Final = 2.0
# 一個資料夾最多拿這麼多名稱：比一次請求最多看的多，叫的人才看得出太多
MAX_VIEW_NAMES: Final = 20_001


class _Patience:
    """別人占著時再試。``seconds`` 是全部加起來最多等多久。"""

    def __init__(self, seconds: float, sleep: Callable[[float], None]) -> None:
        self._waits, self._sleep = round(seconds / _HELD_SECONDS), sleep

    def __call__[T](self, work: Callable[[], T]) -> T:
        tries = _HELD_TRIES
        while True:
            try:
                return work()
            except InUse:
                if not tries or not self._waits:
                    raise
            tries -= 1
            self._waits -= 1
            self._sleep(_HELD_SECONDS)


class CageFiles:
    """一次檢查用一個。``opened`` 是這個籠子能用時該有的權限。"""

    def __init__(
        self, api: CageApi, opened: Table, *, sleep: Callable[[float], None] = time.sleep
    ) -> None:
        self._api, self._table = api, opened
        self._patiently = _Patience(_WAIT_SECONDS, sleep)

    def lstat(self, path: str) -> EntryInfo | None:
        """一項的狀態；改名、刪除的那一瞬間也會像連結，所以叫的人不能一次就算數。"""
        try:
            with self._api.open_item(path, PEEK) as item:
                # 走訪用不到時間與隱藏
                return EntryInfo(item.is_dir, item.size, 0, _elsewhere(item, path), is_hidden=False)
        except FileNotFoundError:
            return None

    def children(self, path: str) -> list[str]:
        """資料夾裡的名稱；太多的列到看得出太多就停，全部列出來會先用完記憶體。"""
        return self._api.children(path, MAX_EXEC_SCAN_ENTRIES + 1)

    def read(self, path: str, limit: int) -> bytes:
        """讀檔案開頭。"""
        return self._reading(path, lambda item: item.read(limit))

    def digest(self, path: str, size: int, beat: Callable[[], None]) -> str:
        """開頭這麼多的 SHA-256。打開了、讀到一半被鎖住的不再試：大檔從頭算會讀好幾遍。"""

        def whole(item: Item) -> str:
            try:
                return digest_of_parts(item.read, size, beat)
            except InUse as exc:
                raise OSError(*exc.args) from exc

        return self._reading(path, whole)

    def opened(self, path: str) -> str:
        """開放給使用者、系統、這個籠子以外的人時，回它的權限；沒有是空的。"""
        text = self._reading(path, lambda item: item.permissions(), LOOK)
        return text if given_to_others(text, self._table) else ""

    def _reading[T](self, path: str, work: Callable[[Item], T], how: str = READ) -> T:
        def once() -> T:
            with self._api.open_item(path, how) as item:
                if _elsewhere(item, path):
                    # 核對過之後才換掉的
                    raise Linked(path)
                return work(item)

        return self._patiently(once)


def _elsewhere(item: Item, path: str) -> bool:
    """它是連結，或路上經過連結：打開的不是 ``path`` 寫的那一個。"""
    return bool(item.tag & NAME_SURROGATE) or item.final != path


def look_inside(api: CageApi, user: str, cage: Cage, **options: Any) -> ScanResult:
    """把一個籠子的資料夾看一遍。"""
    files = CageFiles(api, permission_table(user, cage.name, api.canonical))
    with api.open_item(cage.path, LOOK) as root:
        # 磁碟上的寫法：每一項都拿真的位置來比
        folder = root.final
    return scan_folder(folder, fs=files, clock=time.monotonic, opened=files.opened, **options)


class CageView:
    """靈魂直接看一個可以跑程式的資料夾。一件工作用一個，用 ``look_at`` 開。

    裡面的程式可能同時在改，小幫手又看得到整台電腦，所以交出去的只能是這個資料夾裡的：每一項都從拿著
    的根目錄往下開，路上碰到連結就停；要核對的都問打開的那個把手，核對完才從它讀、從它列。路徑都是
    「開放的資料夾＋裡面的」，和一般資料夾的讀法一樣。
    """

    def __init__(self, api: CageApi, path: str, root: Item, patiently: _Patience) -> None:
        self._api, self._root, self._above = api, root, len(parts_of(path))
        self._patiently = patiently

    def lstat(self, path: str) -> EntryInfo | None:
        """一項的狀態；是連結的只說是連結。"""
        try:
            with self._open(path, PEEK) as item:
                return EntryInfo(item.is_dir, item.size, 0, is_reparse=False, is_hidden=False)
        except Linked:
            return EntryInfo(is_dir=False, size=0, mtime_ns=0, is_reparse=True, is_hidden=False)
        except FileNotFoundError:
            return None

    def children(self, path: str) -> list[str]:
        """資料夾裡的名稱，排序過，最多 ``MAX_VIEW_NAMES`` 個。"""

        def once() -> list[str]:
            with self._open(path, READ) as item:
                return sorted(item.names(MAX_VIEW_NAMES))

        return self._patiently(once)

    def read(self, path: str, limit: int) -> bytes:
        """讀檔案開頭。在別處還有名稱的不讀：可能是資料夾外面的檔案。"""

        def once() -> bytes:
            with self._open(path, READ) as item:
                if item.is_dir:
                    raise Refused("not_a_file")
                if item.links() != 1:
                    raise Refused("hard_link")
                return item.read(limit)

        return self._patiently(once)

    @contextmanager
    def _open(self, path: str, how: str) -> Iterator[Item]:
        inner = parts_of(path)[self._above :]
        with self._api.open_item("\\".join(inner), how, self._root) as item:
            if not item.links():
                raise FileNotFoundError(path)
            # 標籤與佔位和一般資料夾一樣，不分種類都不碰
            strange = item.tag or item.attributes & PLACEHOLDER_ATTRIBUTES
            if strange or not self._is_at(item.final, inner):
                raise Linked(path)
            yield item

    def _is_at(self, final: str, inner: tuple[str, ...]) -> bool:
        """真的在該在的地方。根目錄要一字不差：不分大小寫比，``ß`` 和 ``ss`` 會變成同一個。"""
        root, found = parts_of(self._root.final), parts_of(final)
        here, rest = found[: len(root)], found[len(root) :]
        return here == root and [p.casefold() for p in rest] == [p.casefold() for p in inner]


@contextmanager
def look_at(
    api: CageApi, cage: Cage, path: str, *, sleep: Callable[[float], None] = time.sleep
) -> Iterator[CageView]:
    """拿著根目錄，給靈魂看用。已經換成別的資料夾或連結的當作沒有開放。"""
    patiently = _Patience(_VIEW_WAIT_SECONDS, sleep)
    with ExitStack() as held:
        root = patiently(lambda: held.enter_context(api.open_item(path, READ)))
        if root.tag or not root.is_dir or not same_folder(root, cage):
            raise Refused("not_open")
        yield CageView(api, path, root, patiently)

"""籠子的紀錄、開放與收回的順序（ADR-0353 PR 4b）。

紀錄和開放名單放在同一個檔、一次寫完（``grants.py``），兩邊不會對不上：

- ``making``：正在開放。當機、失敗、取消都只刪身分，不碰還沒處理的項目（它沒跑過程式）。
- ``ready``：可以用。只有它會變成 ``closing``。
- ``closing``：要收回。換掉根目錄的權限（之後就算名單沒存進去也不會再能用）再整理。裡面的程式還沒
  收乾淨（PR 4c-2）的，這一遍照樣馬上做：真正讓它讀寫不了的是逐項整理；收乾淨之後再整理一遍。
- ``spent``：資料夾的事做完了，只剩刪身分，或有要人留意的。不佔位置。

身分要等裡面的程式都收乾淨才刪：Windows 靠它認出還活著的是誰的。

每一筆收回、每一次刪身分各跑各的執行緒：別的程式拿著資料夾不放，就能讓改權限的那一步一直等，
不能因此連身分都刪不掉，或讓別的籠子收不回來。
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict, dataclass, fields
from functools import partial
from typing import TYPE_CHECKING, Any, Final

from touka_local.cage_folder import (
    CHANGE,
    HOLD,
    LOOK,
    MAX_LEFT_NAMES,
    NAME_SURROGATE,
    Progress,
    cage_sid,
    is_cage_name,
    item_check,
    lock_folder,
    new_cage_name,
    permission_table,
    tidy_folder,
)
from touka_local.errors import InUse, Refused
from touka_local.executable_scan import accepted, shown_items
from touka_local.paths import is_plain_absolute, same_path

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager

    from touka_local.cage_folder import CageApi, Item, Table
    from touka_local.exec_records import ExecRecords
    from touka_local.executable_scan import ScanResult
    from touka_local.grants import Grant, GrantBook, Seen

logger = logging.getLogger(__name__)

MAKING: Final = "making"
READY: Final = "ready"
CLOSING: Final = "closing"
SPENT: Final = "spent"
_STATES: Final = frozenset({MAKING, READY, CLOSING, SPENT})
# left_count 是這個值：整個資料夾都沒有整理（找不到、被換過，或權限被別的程式改過）
WHOLE_FOLDER: Final = -1
RETRY_SECONDS: Final = 30.0
_WAIT_SECONDS: Final = 0.2
# 重新開放時，等上一個籠子的程式收乾淨最多這麼久；正常一兩秒。比「還沒停乾淨」的期限（30 秒）長一點
_SETTLE_SECONDS: Final = 35.0


@dataclass(frozen=True)
class Cage:
    """一個籠子。識別碼從名稱算，不存。"""

    name: str
    path: str
    volume: int
    file: int
    state: str = MAKING
    # 身分還沒刪掉
    identity: bool = True
    # 整理完要人留意的：前幾個名稱（籠子取的，只拿來顯示）與總數
    left: tuple[str, ...] = ()
    left_count: int = 0

    @property
    def occupies(self) -> bool:
        """這個位置（含上層與裡面）現在不能開放，檔案工具也不能用。"""
        return self.state in {MAKING, CLOSING}

    @property
    def finished(self) -> bool:
        """沒有要做的事，也沒有要說的事。"""
        return self.state == SPENT and not self.identity and self.left_count == 0


def cage_entry(cage: Cage) -> dict[str, Any]:
    """存檔的一筆。"""
    return asdict(cage)


def parse_cage(entry: object) -> Cage | None:
    """讀回一筆；欄位、型別不對，或名稱不是小幫手取的，都當讀不懂。``left`` 的內容不檢查。"""
    if not isinstance(entry, dict) or set(entry) != {item.name for item in fields(Cage)}:
        return None
    numbers = (entry["volume"], entry["file"], entry["left_count"])
    left = entry["left"]
    if (
        not is_cage_name(entry["name"])
        or not isinstance(entry["path"], str)
        or not is_plain_absolute(entry["path"])
        or any(not isinstance(n, int) or isinstance(n, bool) for n in numbers)
        or not isinstance(entry["state"], str)
        or entry["state"] not in _STATES
        or not isinstance(entry["identity"], bool)
        or not isinstance(left, list)
        or len(left) > MAX_LEFT_NAMES
        or not all(isinstance(name, str) for name in left)
    ):
        return None
    return Cage(**{**entry, "left": tuple(left)})


class OpenStopped(Refused):
    """開放做到一半停下來；``changed`` 是已經改掉權限的項數。"""

    def __init__(self, code: str, detail: str, changed: int) -> None:
        super().__init__(code, detail)
        self.changed = changed


class CageKeeper:
    """開放與收回。只有主視窗能叫 ``open_executable``；``tick`` 由主視窗固定叫。"""

    def __init__(
        self,
        *,
        grants: GrantBook,
        records: ExecRecords,
        api: CageApi,
        user: str,
        clock: Callable[[], float],
        spawn: Callable[[Callable[[], None]], None],
        unsettled: Callable[[], frozenset[str]] = frozenset,
    ) -> None:
        self._grants = grants
        self._records = records
        self._api = api
        self._user = user
        self._clock = clock
        self._spawn = spawn
        # 裡面的程式還沒收乾淨的（run_records.CageRuns）
        self._unsettled = unsettled
        # 第一遍整理過、在等程式收乾淨的；只放記憶體，重開就再整理一次
        self._tidied: set[str] = set()
        self._closed = permission_table(user, None, api.canonical)
        self._lock = threading.Lock()
        # 正在做的（工作、籠子名稱）與做不成的下次什麼時候再試
        self._busy: set[tuple[str, str]] = set()
        self._again: dict[tuple[str, str], float] = {}
        self._told: set[tuple[str, str]] = set()
        self._now_at = ""

    # --- 開放 ---

    def held(self, path: str) -> AbstractContextManager[Item]:
        """不跟隨連結地打開一個資料夾；開著的時候它換不掉。"""
        return self._api.open_item(path, HOLD)

    def scan(
        self, path: str, *, prepare: Callable[..., None] | None = None, **options: Any
    ) -> ScanResult:
        """給人看清單之前的走訪：擁有者不對、有程式開著寫的，這時就說，什麼都還沒改。

        ``prepare`` 在走訪之前往裡面放東西：清單上就看得到它（ADR-0353 PR 6b）。
        """
        check = item_check(self._api, self._closed.owner)
        try:
            with self._api.open_item(path, HOLD) as root:
                check(path, "")
                if prepare is not None:
                    prepare(path, cancelled=options["cancelled"], progress=options["progress"])
                return self._grants.scan(
                    path, check_each=check, identity=(root.volume, root.file), **options
                )
        except OSError as exc:
            raise Refused("in_use" if isinstance(exc, InUse) else "unreadable") from exc

    def open_executable(
        self,
        scan: ScanResult,
        *,
        online: bool,
        cancelled: Callable[[], bool],
        progress: Callable[[int], None],
        verify: Callable[[Callable[[], bool]], None] = lambda _cancelled: None,
        asked: Seen | None = None,
        **options: Any,
    ) -> Grant:
        """人看過 ``scan``、按了確認：建籠子、設權限、再走訪一次，最後才進名單。

        ``online`` 是視窗寫的「之後能不能上網」（ADR-0382）；``asked`` 是確認視窗畫的那一刻
        （ADR-0383），主視窗不給。
        ``verify`` 在權限設好之後再看一次自己放的東西，不對就丟 ``Refused``；拿到的是
        「按了取消沒有」，要看很久的中途就看。
        """
        path = self._grants.check_can_add_executable(scan.path)
        before, spent = self._grants.start_reopening(path, asked)
        for old in spent:
            self._finish(old, cancelled)
        cage = Cage(new_cage_name(), path, *scan.identity)
        self._grants.begin_executable(cage, scan, before)

        def step(rel: str) -> None:
            if cancelled():
                raise Refused("cancelled")
            self._now_at = rel
            progress(done.changed)

        done = Progress(step)
        try:
            options |= {"cancelled": cancelled, "progress": progress}
            finish = partial(
                self._grants.finish_executable, cage.name, before, online=online, asked=asked
            )
            return self._make(cage, scan, done, verify, finish, **options)
        except Refused as exc:
            raise OpenStopped(exc.code, exc.detail, done.changed) from exc
        except InUse as exc:
            raise OpenStopped("in_use", "", done.changed) from exc
        except OSError as exc:
            logger.exception("making a cage failed")
            raise OpenStopped("cage_failed", "", done.changed) from exc
        finally:
            self._now_at = ""
            # 沒做完的只剩刪身分，下一次 tick 就做
            self._grants.give_up(cage.name)

    def _finish(self, old: str, cancelled: Callable[[], bool]) -> None:
        """上一個籠子留下的東西先整理好；之後開放失敗就只要刪身分。``tick`` 先做了就等它。"""
        deadline = self._clock() + _SETTLE_SECONDS
        while True:
            settled = old not in self._unsettled()
            claimed = self._claim("close", old)
            if claimed:
                self._run("close", old, self._close)
            if cancelled():
                raise Refused("cancelled")
            if claimed and settled:
                return
            if not settled and self._clock() >= deadline:
                raise Refused("cage_not_stopped")
            time.sleep(_WAIT_SECONDS)

    def _make(
        self,
        cage: Cage,
        scan: ScanResult,
        done: Progress,
        verify: Callable[[Callable[[], bool]], None],
        finish: Callable[[], Grant],
        **options: Any,
    ) -> Grant:
        if self._api.create_identity(cage.name) != cage_sid(cage.name):
            raise Refused("cage_failed")
        table = self._opened(cage)
        with self._api.open_item(cage.path, HOLD) as root:
            # 磁碟上的寫法（大小寫）可能和人選的不同，往下都用它
            folder = root.final
            if not _same_folder(root, cage) or not same_path(folder, cage.path):
                raise Refused("scan_changed")
            lock_folder(self._api, folder, table, done)
            check = item_check(self._api, table.owner, table)
            check(folder, "")

            def look(path: str, rel: str) -> None:
                self._now_at = rel
                check(path, rel)

            again = self._grants.scan(folder, check_each=look, identity=scan.identity, **options)
            # 特殊權限剛剛才設過，一定不同；其他的要和人看過的一樣
            if (again.auto_run, again.secrets, again.odd_names) != (
                scan.auto_run,
                scan.secrets,
                scan.odd_names,
            ):
                raise Refused("folder_busy")
            verify(options["cancelled"])
            if options["cancelled"]():
                raise Refused("cancelled")
            # 只記清單上顯示得出來的：其餘開放之後再請人看（ADR-0353 PR 4e）
            self._records.save_baseline(folder, accepted(shown_items(again.auto_run)))
            return finish()

    def _opened(self, cage: Cage) -> Table:
        return permission_table(self._user, cage.name, self._api.canonical)

    # --- 收回 ---

    def tick(self) -> None:
        """有要收回的就開始、做不成的再試、名單沒存進去的再存。每一件各開一個執行緒。"""
        if self._grants.unsaved:
            self._start("save", "", lambda _name: self._grants.save_again())
        for cage in self._grants.cages():
            if cage.state == CLOSING:
                self._start("close", cage.name, self._close)
            if cage.state in {CLOSING, SPENT} and cage.identity:
                self._start("identity", cage.name, self._delete_identity)

    def working_at(self) -> str:
        """正在開放的那一個做到哪一項（畫面用）。"""
        return self._now_at

    def _start(self, kind: str, name: str, work: Callable[[str], None]) -> None:
        if self._clock() >= self._again.get((kind, name), 0.0) and self._claim(kind, name):
            try:
                self._spawn(lambda: self._run(kind, name, work))
            except RuntimeError:
                # 現在開不了新的執行緒：放掉，下次再試
                self._done(kind, name)

    def _claim(self, kind: str, name: str) -> bool:
        """同一件事同時只有一個在做。"""
        with self._lock:
            if (kind, name) in self._busy:
                return False
            self._busy.add((kind, name))
            self._again[kind, name] = self._clock() + RETRY_SECONDS
            return True

    def _run(self, kind: str, name: str, work: Callable[[str], None]) -> None:
        try:
            work(name)
            self._told.discard((kind, name))
        except Exception:
            # 留下的東西是籠子的：出什麼錯都只是下次再試。一直失敗時只記第一次，才不會洗掉別的紀錄
            if (kind, name) not in self._told:
                self._told.add((kind, name))
                logger.exception("cage %s failed", kind)
        finally:
            self._done(kind, name)

    def _done(self, kind: str, name: str) -> None:
        with self._lock:
            self._busy.discard((kind, name))

    def _delete_identity(self, name: str) -> None:
        if name in self._unsettled():
            return
        self._api.delete_identity(name)
        self._grants.change_cage(name, identity=False)

    def _close(self, name: str) -> None:
        cage = self._grants.cage(name)
        # 先看收乾淨了沒再動手：整理到一半才收乾淨的，還要再一遍
        settled = name not in self._unsettled()
        if cage is None or cage.state != CLOSING or (name in self._tidied and not settled):
            return
        left: tuple[str, ...] = ()
        count = WHOLE_FOLDER
        if self._release(cage):
            with self._api.open_item(cage.path, HOLD) as root:
                # 上一個把手已經關了：中間被換成別的資料夾就不整理
                if _same_folder(root, cage):
                    opened = self._opened(cage)
                    left, count = tidy_folder(self._api, root.final, opened, self._closed)
        if cage.left_count > 0 and count != WHOLE_FOLDER:
            # 上一遍改好的，這一遍看不出來；兩遍都看到的只算一次
            new = tuple(item for item in left if item not in cage.left)
            count += cage.left_count - (len(left) - len(new))
            left = (*cage.left, *new)[:MAX_LEFT_NAMES]
        state = SPENT if settled else CLOSING
        self._grants.change_cage(name, state=state, left=left, left_count=count)
        (self._tidied.discard if settled else self._tidied.add)(name)

    def _release(self, cage: Cage) -> bool:
        """換掉根目錄的權限；找不到，或不是這個籠子的資料夾就不碰，回 False。"""
        if not self._grants.may_close(cage.path):
            return False
        try:
            with self._api.open_item(cage.path, CHANGE) as root:
                mine = {self._opened(cage).root, self._closed.root}
                if not _same_folder(root, cage) or root.permissions() not in mine:
                    return False
                root.set_permissions(self._closed.root)
                return not root.tag & NAME_SURROGATE
        except FileNotFoundError:
            return False


def _same_folder(root: Item, cage: Cage) -> bool:
    return (root.volume, root.file) == (cage.volume, cage.file)


def cage_is_ready(api: CageApi, user: str) -> Callable[[Cage], bool]:
    """``GrantBook`` 每次判斷能不能用時問：還是同一個資料夾、權限還是這個籠子的。"""

    def ready(cage: Cage) -> bool:
        table = permission_table(user, cage.name, api.canonical)
        try:
            with api.open_item(cage.path, LOOK) as root:
                same = _same_folder(root, cage) and not root.tag
                return same and root.permissions() == table.root
        except OSError:
            return False

    return ready

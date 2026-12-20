"""可以跑程式的資料夾的定期檢查（ADR-0353 PR 4e）：什麼時候看、和基準比、要你看的、看不完就停用。

這是提醒，不是擋：籠子裡的程式改了會用使用者的身分自動執行的檔，通知並等人看過，程式照跑。只有連續
三次看不完（連結、太多、讀不到……不分原因）才停用：改名、刪除的瞬間也會像連結，一次就停會誤停正在裝
套件的。看的時候程式還在跑的話，結果只能參考，全部停下來之後那一次才可靠。

``tick`` 由主視窗固定叫；每個籠子各一條執行緒，一個卡住不耽誤別的。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

from touka_local.errors import Refused
from touka_local.executable_scan import MAX_EXEC_SCAN_ENTRIES, accepted, shown_items
from touka_local.rules import RANK_QUIET

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from touka_local.cages import Cage
    from touka_local.exec_records import ExecRecords
    from touka_local.executable_scan import AutoRunItem, ScanResult
    from touka_local.grants import GrantBook

logger = logging.getLogger(__name__)

_MINUTE: Final = 60.0
_IDLE_SECONDS: Final = 24 * 60 * _MINUTE
_RUNNING_SECONDS: Final = 30 * _MINUTE
_AFTER_RUN_SECONDS: Final = 5 * _MINUTE
_RETRY_SECONDS: Final = _MINUTE
# 連續幾次看不完就停用；一次最多看多久
_MISSES: Final = 3
_LOOK_SECONDS: Final = 30 * _MINUTE
# 過了期限還沒停下來的：真的卡在 Windows 裡
_STUCK_SECONDS: Final = _LOOK_SECONDS + 5 * _MINUTE
# 還沒看過之前，同一個資料夾最多多久通知一次
_TELL_SECONDS: Final = 60 * _MINUTE
NEARLY_FULL: Final = MAX_EXEC_SCAN_ENTRIES * 8 // 10
_DRIVES_SECONDS: Final = 10 * _MINUTE

# 名單那一列要寫的
WORD_STOPPED: Final = "stopped"
WORD_NEW: Final = "new"
WORD_FILLING: Final = "filling"
WORD_STUCK: Final = "stuck"

_Key = tuple[str, bool]


@dataclass(frozen=True)
class Finding:
    """視窗上的一份：每一類只有顯示得出來的。按「看過了」記下的就是這一份。"""

    cage: Cage
    new: tuple[AutoRunItem, ...]
    changed: tuple[AutoRunItem, ...]
    opened: tuple[AutoRunItem, ...]
    # 先前看到，現在不見或變回原樣了
    gone: tuple[AutoRunItem, ...]
    gone_more: int
    # 這一次沒顯示的還有幾筆
    hidden: int


@dataclass
class _State:
    """一個籠子看得怎麼樣。"""

    # 正在看，從什麼時候開始；上一次什麼時候看完（或放棄）
    since: float | None = None
    at: float | None = None
    # 上一次開始看的時候跑完過幾個
    ended: int = 0
    # 上一次沒有結果；連續幾次看不完
    again: bool = False
    misses: int = 0
    entries: int = 0
    # 和基準不同的、先前看到但現在不見的（只留前幾筆與總數）、通知過的
    known: set[_Key] = field(default_factory=set)
    pending: dict[_Key, AutoRunItem] = field(default_factory=dict)
    gone: dict[_Key, AutoRunItem] = field(default_factory=dict)
    gone_more: int = 0
    told: set[_Key] = field(default_factory=set)
    told_at: float | None = None


class CageWatch:
    """``grants``、``records`` 是名單與基準；``ready`` 看根目錄還是不是這個籠子的。"""

    def __init__(
        self,
        *,
        grants: GrantBook,
        records: ExecRecords,
        ready: Callable[[Cage], bool],
        look: Callable[[Cage, Callable[[], bool]], ScanResult],
        used: Callable[[str], tuple[bool, int]],
        clock: Callable[[], float],
        spawn: Callable[[Callable[[], None]], None],
    ) -> None:
        """``look`` 走訪一遍（籠子, 要不要停）；``used`` 回籠子裡有沒有在跑、跑完過幾個。"""
        self._grants, self._records = grants, records
        self._ready, self._look, self._used = ready, look, used
        self._clock, self._spawn = clock, spawn
        self._lock = threading.Lock()
        self._states: dict[str, _State] = {}
        # 停用的原因（代碼, 相對路徑），用位置記，留到重新開放或拿掉；人還沒看過的
        self._stopped: dict[str, tuple[str, str]] = {}
        self._unseen: set[str] = set()
        self._events: list[tuple[str, str]] = []

    # --- 主視窗固定叫 ---

    def tick(self) -> None:
        """該看的開始看，延後的通知到時間就發。"""
        cages = self._grants.watched()
        waiting = {grant.path for grant in self._grants.grants() if grant.executable}
        waiting -= {cage.path for cage in cages}
        due = []
        with self._lock:
            self._states = {cage.name: self._states.get(cage.name, _State()) for cage in cages}
            self._stopped = {path: why for path, why in self._stopped.items() if path in waiting}
            self._unseen &= waiting
            for cage in cages:
                state = self._states[cage.name]
                running, ended = self._used(cage.name)
                if self._is_due(state, ended, running=running):
                    state.since = self._clock()
                    due.append((cage, state, ended))
                self._tell(cage, state)
        for cage, state, ended in due:
            try:
                self._spawn(
                    lambda cage=cage, state=state, ended=ended: self._work(cage, state, ended)
                )
            except RuntimeError:
                # 現在開不了新的執行緒：等一下再試
                with self._lock:
                    state.since, state.at, state.again = None, self._clock(), True

    def _is_due(self, state: _State, ended: int, *, running: bool) -> bool:
        if state.since is not None:
            return False
        if state.at is None:
            return True
        wait = _RUNNING_SECONDS if running else _IDLE_SECONDS
        if state.again:
            wait = _RETRY_SECONDS
        elif ended != state.ended:
            wait = _AFTER_RUN_SECONDS
        return self._clock() - state.at >= wait

    # --- 看一遍（自己的執行緒）---

    def _work(self, cage: Cage, state: _State, ended: int) -> None:
        scan, base, problem = None, {}, None
        if self._still(cage):
            try:
                base = self._records.load_baseline(cage.path)
                scan = self._look(cage, self._too_late(state))
            except Refused as exc:
                problem = exc
            except OSError:
                problem = Refused("unreadable")
            except Exception:
                logger.exception("looking through a folder that runs programs failed")
                problem = Refused("internal")
        if not self._still(cage):
            # 拿掉了，或根目錄不在、被換過：看到的不是它的，也不算看不完
            scan = problem = None
        with self._lock:
            state.since, state.at, state.ended = None, self._clock(), ended
            state.again = scan is None
            if scan is not None:
                state.misses = 0
                self._compare(state, scan, base)
            elif problem is not None:
                state.misses += 1
        if problem is not None and state.misses >= _MISSES:
            self._stop(cage, problem)

    def _still(self, cage: Cage) -> bool:
        return self._grants.still_watched(cage) and self._ready(cage)

    def _too_late(self, state: _State) -> Callable[[], bool]:
        deadline = (state.since or 0.0) + _LOOK_SECONDS
        return lambda: self._clock() > deadline

    def _stop(self, cage: Cage, problem: Refused) -> None:
        code = "too_slow" if problem.code == "cancelled" else problem.code
        if not self._grants.stop_using(cage):
            return
        logger.warning("a folder that runs programs was stopped: %s", code)
        with self._lock:
            self._stopped[cage.path] = (code, problem.detail)
            self._unseen.add(cage.path)
            self._events.append((WORD_STOPPED, cage.path))

    def _compare(self, state: _State, scan: ScanResult, base: dict[_Key, str]) -> None:
        """和人看過的比：相對路徑與雜湊；大小、時間不比。"""
        now = {
            (item.rel, item.opened): item
            for item in scan.auto_run
            if base.get((item.rel, item.opened)) != item.sha256
        }
        before = {**state.gone, **state.pending}
        left = shown_items(item for key, item in before.items() if key not in now)
        state.gone_more += len(before.keys() - now.keys()) - len(left)
        state.gone = {(item.rel, item.opened): item for item in left}
        state.pending, state.known, state.entries = now, set(base), scan.entries_seen
        state.told &= now.keys() | state.gone.keys()
        if now:
            logger.info("%d new or changed files that run by themselves", len(now))

    # --- 給人看的 ---

    def _tell(self, cage: Cage, state: _State) -> None:
        """拿著鎖呼叫。還沒通知過的才通知；還沒看過之前隔久一點，期間新的延到那時。"""
        loud = {key for key, item in state.pending.items() if item.rank != RANK_QUIET}
        wait = state.told_at is not None and self._clock() - state.told_at < _TELL_SECONDS
        if wait or loud <= state.told:
            return
        state.told |= loud
        state.told_at = self._clock()
        self._events.append((WORD_NEW, cage.path))

    def take_events(self) -> list[tuple[str, str]]:
        """要說一次的：（哪一種, 資料夾的位置）。"""
        with self._lock:
            events, self._events = self._events, []
        return events

    def wants_you(self) -> bool:
        """系統匣圖示要不要有記號。"""
        with self._lock:
            return bool(self._unseen) or any(
                item.rank != RANK_QUIET
                for state in self._states.values()
                for item in (*state.pending.values(), *state.gone.values())
            )

    def word(self, path: str) -> str | None:
        """名單那一列要寫什麼；沒事是 None。"""
        with self._lock:
            if path in self._stopped:
                return WORD_STOPPED
            cage = self._cage_at(path)
            state = None if cage is None else self._states.get(cage.name)
            if state is None:
                return None
            if state.pending or state.gone:
                return WORD_NEW
            if state.entries > NEARLY_FULL:
                return WORD_FILLING
            stuck_at = self._clock() if state.since is None else state.since + _STUCK_SECONDS
            return WORD_STUCK if self._clock() > stuck_at else None

    def stopped(self, path: str) -> tuple[str, str] | None:
        """停用的原因：（代碼, 相對路徑）。"""
        return self._stopped.get(path)

    def notice(self, path: str) -> None:
        """人看過停用的原因了。"""
        with self._lock:
            self._unseen.discard(path)

    def finding(self, path: str) -> Finding | None:
        """這個位置要你看的；沒有是 None。"""
        cage = self._cage_at(path)
        with self._lock:
            state = None if cage is None else self._states.get(cage.name)
            if cage is None or state is None or not (state.pending or state.gone):
                return None
            waiting = state.pending
            opened = [item for item in waiting.values() if item.opened]
            files = {key: item for key, item in waiting.items() if not item.opened}
            kinds = [
                shown_items(item for key, item in files.items() if key not in state.known),
                shown_items(item for key, item in files.items() if key in state.known),
                shown_items(opened),
            ]
            return Finding(
                cage,
                *(tuple(kind) for kind in kinds),
                gone=tuple(state.gone.values()),
                gone_more=state.gone_more,
                hidden=len(waiting) - sum(map(len, kinds)),
            )

    def accept(self, finding: Finding) -> bool:
        """人按了「看過了」：只有畫面上的算。已經拿掉或重新開放過的不算，回 False。"""
        seen = accepted((*finding.new, *finding.changed, *finding.opened))
        if not self._grants.accept_baseline(finding.cage, seen):
            return False
        with self._lock:
            state = self._states.get(finding.cage.name)
            if state is not None:
                state.known |= seen.keys()
                # 視窗開著的時候又變了的，還沒看過
                state.pending = {
                    key: item for key, item in state.pending.items() if seen.get(key) != item.sha256
                }
                state.gone, state.gone_more = {}, 0
                state.told &= state.pending.keys()
                state.told_at = None
        return True

    def _cage_at(self, path: str) -> Cage | None:
        return next((cage for cage in self._grants.watched() if cage.path == path), None)


class DriveWatch:
    """記不住權限的磁碟（FAT、exFAT）：籠子的權限擋不住，租約開著時各提醒一次。"""

    def __init__(
        self,
        *,
        look: Callable[[], Iterable[str]],
        clock: Callable[[], float],
        spawn: Callable[[Callable[[], None]], None],
    ) -> None:
        """``look`` 回現在有哪幾個，會讀磁碟，在背景叫。"""
        self._look, self._clock, self._spawn = look, clock, spawn
        self._next_at = 0.0
        self._working = False
        # 這次看到的；還沒看完是 None
        self._found: frozenset[str] | None = None
        self._told: frozenset[str] = frozenset()

    def tick(self, *, leased: bool) -> list[str]:
        """主視窗每一輪叫；回現在要提醒的磁碟。"""
        if not leased:
            self._told, self._found, self._next_at = frozenset(), None, 0.0
            return []
        found, self._found = self._found, None
        new = [] if found is None else sorted(found - self._told)
        if found is not None:
            # 拔掉的忘掉，再插會再說
            self._told = found
        if not self._working and self._clock() >= self._next_at:
            self._next_at = self._clock() + _DRIVES_SECONDS
            self._working = True
            try:
                self._spawn(self._work)
            except RuntimeError:
                self._working = False
        return new

    def _work(self) -> None:
        try:
            self._found = frozenset(self._look())
        except OSError:
            logger.exception("looking at the drives failed")
        finally:
            self._working = False

"""可以跑程式的資料夾的定期檢查（ADR-0353 PR 4e）：什麼時候看、和基準比、要你看的、看不完就停用。

這是提醒，不是擋：有新的、變了的就通知，等人看過，程式照跑。只有連續三次看不完（不分原因）才停用：
改名、刪除的瞬間也會像連結，一次就停會誤停正在裝套件的。程式還在跑的時候看到的只能參考。

``tick`` 由主視窗固定叫；每個籠子各一條執行緒，一個卡住不耽誤別的。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from itertools import islice
from typing import TYPE_CHECKING, Final

from touka_local.cages import CLOSING
from touka_local.errors import Refused
from touka_local.executable_scan import MAX_EXEC_SCAN_ENTRIES, accepted, shown_items, tried
from touka_local.rules import RANK_QUIET

if TYPE_CHECKING:
    from collections.abc import Callable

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
# 過了期限還沒停下來的：卡在 Windows 裡，占著檔不放的程式做得到
_STUCK_SECONDS: Final = _LOOK_SECONDS + 5 * _MINUTE
# 還沒看過之前，同一個資料夾最多多久通知一次
_TELL_SECONDS: Final = 60 * _MINUTE
NEARLY_FULL: Final = MAX_EXEC_SCAN_ENTRIES * 8 // 10
_DRIVES_SECONDS: Final = 10 * _MINUTE
# 問不到醒著多久時，一次最多當成過了多久
_MAX_STEP_SECONDS: Final = _MINUTE
# 不見的裡面沒有名稱的，最多記幾筆；一直放一直刪的程式不能讓它一直變大
MAX_UNNAMED: Final = 10_000

# 名單那一列要寫的，照這個先後
WORD_TIDYING: Final = "tidying"
WORD_STOPPED: Final = "stopped"
WORD_NEW: Final = "new"
WORD_FILLING: Final = "filling"
# 要人看的分四類
NEW: Final = "new"
CHANGED: Final = "changed"
OPENED: Final = "opened"
GONE: Final = "gone"

_Key = tuple[str, bool]


@dataclass(frozen=True)
class Finding:
    """視窗上的一份，按「看過了」記下的就是它。"""

    cage: Cage
    # 每一類只有顯示得出來的；``GONE`` 是先前看到，現在不見或變回原樣的
    kinds: dict[str, list[AutoRunItem]]
    # 不見的另外還有哪些（只有雜湊，沒有名稱）、這一次沒顯示的還有幾筆
    unnamed: frozenset[int]
    hidden: int


@dataclass
class _State:
    """一個籠子看得怎麼樣。"""

    cage: Cage
    # 正在看，從什麼時候開始；上一次什麼時候看完（或放棄）
    since: float | None = None
    at: float | None = None
    # 上一次開始看的時候跑完過幾個
    ended: int = 0
    # 上一次沒有結果；連續幾次看不完
    again: bool = False
    misses: int = 0
    entries: int = 0
    # 基準有的、和基準不同的、先前看到但現在不見的（只留前幾筆，其他的只留雜湊）、通知過的
    known: set[_Key] = field(default_factory=set)
    pending: dict[_Key, AutoRunItem] = field(default_factory=dict)
    gone: dict[_Key, AutoRunItem] = field(default_factory=dict)
    unnamed: frozenset[int] = frozenset()
    told: set[_Key] = field(default_factory=set)
    told_at: float | None = None


class AwakeClock:
    """只算醒著的時間：連睡著的也算的話，睡醒會以為檢查卡住了，把正常的資料夾停用。"""

    def __init__(self, awake: Callable[[], float | None], mono: Callable[[], float]) -> None:
        """``awake`` 偶爾會問不到（None）；``mono`` 連睡著的也算。"""
        self._awake, self._mono = awake, mono
        self._lock = threading.Lock()
        self._now, self._at = 0.0, mono()
        # 醒著的時鐘和這裡差多少；第一次問到才知道
        self._ahead: float | None = None

    def __call__(self) -> float:
        """現在；只會往前。"""
        with self._lock:
            at, awake = self._mono(), self._awake()
            if awake is None:
                # 照平常的往前走，但中間可能睡過，一次最多走這麼多
                self._now += min(at - self._at, _MAX_STEP_SECONDS)
            else:
                if self._ahead is None:
                    self._ahead = self._now - awake
                self._now = max(self._now, awake + self._ahead)
            self._at = at
            return self._now


class CageWatch:
    """``grants``、``records`` 是名單與基準；``ready`` 看根目錄還是不是這個籠子的。"""

    def __init__(
        self,
        *,
        grants: GrantBook,
        records: ExecRecords,
        ready: Callable[[Cage], bool],
        look: Callable[..., ScanResult],
        used: Callable[[str], tuple[bool, int]],
        clock: Callable[[], float],
        spawn: Callable[[Callable[[], None]], None],
    ) -> None:
        """``look`` 走訪一遍（籠子, cancelled=）；``used`` 回籠子裡有沒有在跑、跑完過幾個。"""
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

    def tick(self) -> list[tuple[str, str]]:
        """該看的開始看；回要說一次的（哪一種, 開放的名稱），延後的通知到時間才有。"""
        with self._lock:
            # 拿著鎖才看名單：背景剛停用、剛記下原因的，不能用舊的名單把它清掉
            cages = self._grants.watched()
            names = {grant.path: grant.name for grant in self._grants.grants() if grant.executable}
            waiting = names.keys() - {cage.path for cage in cages}
            self._states = {one.name: self._states.get(one.name, _State(one)) for one in cages}
            self._stopped = {path: why for path, why in self._stopped.items() if path in waiting}
            self._unseen &= waiting
            states = list(self._states.values())
            for state in states:
                self._tell(state)
            events, self._events = self._events, []
        for state in states:
            if (since := state.since) is not None and self._clock() - since > _STUCK_SECONDS:
                # 那條執行緒不會回來說看不完；程式停掉，占著的就放開了
                self._stop(state.cage, Refused("too_slow"))
            running, ended = self._used(state.cage.name)
            if self._is_due(state, ended, running=running):
                state.since = self._clock()
                try:
                    self._spawn(lambda state=state, ended=ended: self._work(state, ended))
                except RuntimeError:
                    # 現在開不了新的執行緒：等一下再試
                    state.since, state.at, state.again = None, self._clock(), True
        return [(kind, names[path]) for kind, path in events if path in names]

    def _is_due(self, state: _State, ended: int, *, running: bool) -> bool:
        if state.since is not None or state.at is None:
            return state.since is None
        wait = _RUNNING_SECONDS if running else _IDLE_SECONDS
        if state.again:
            wait = _RETRY_SECONDS
        elif ended != state.ended:
            wait = _AFTER_RUN_SECONDS
        return self._clock() - state.at >= wait

    # --- 看一遍（自己的執行緒）---

    def _work(self, state: _State, ended: int) -> None:
        cage, deadline = state.cage, self._clock() + _LOOK_SECONDS

        def look() -> bool:
            if not self._still(cage):
                return False
            scan = self._look(cage, cancelled=lambda: self._clock() > deadline)
            # 拿掉了，或根目錄不在、被換過：看到的不是它的，也不算看不完
            if not self._still(cage):
                return False
            with self._lock:
                # 看完才讀、比完才放：途中人按了「看過了」，不再問一次
                self._compare(state, scan, self._records.load_baseline(cage.path))
            return True

        done, problem = tried(look)
        if not self._still(cage):
            problem = None
        with self._lock:
            state.at, state.ended, state.again = self._clock(), ended, not done
            state.misses = 0 if done else state.misses + (problem is not None)
            state.since = None
        if problem is not None and state.misses >= _MISSES:
            self._stop(cage, problem)

    def _still(self, cage: Cage) -> bool:
        return self._grants.still_watched(cage) and self._ready(cage)

    def _stop(self, cage: Cage, problem: Refused) -> None:
        if not self._grants.stop_using(cage):
            return
        code = "too_slow" if problem.code == "cancelled" else problem.code
        logger.warning("a folder that runs programs was stopped: %s", code)
        with self._lock:
            self._stopped[cage.path] = (code, problem.detail)
            self._unseen.add(cage.path)
            self._events.append((WORD_STOPPED, cage.path))

    def _compare(self, state: _State, scan: ScanResult, base: dict[_Key, str]) -> None:
        """和人看過的比：相對路徑與雜湊。"""
        now = {item.mark: item for item in scan.auto_run if base.get(item.mark) != item.sha256}
        before = {**state.gone, **state.pending}
        left = shown_items(item for key, item in before.items() if key not in now)
        state.gone = {item.mark: item for item in left}
        # 回來了的不算不見；記名字的雜湊，同一筆來來去去只算一次
        rest = {hash(key) for key in before.keys() - now.keys() - state.gone.keys()}
        rest |= state.unnamed - {hash(key) for key in now}
        state.unnamed = frozenset(islice(rest, MAX_UNNAMED))
        state.pending, state.known, state.entries = now, set(base), scan.entries_seen
        state.told &= now.keys() | state.gone.keys()

    # --- 給人看的 ---

    def _tell(self, state: _State) -> None:
        """拿著鎖呼叫。還沒通知過的才通知；還沒看過之前隔久一點，期間新的延到那時。"""
        loud = {key for key, item in state.pending.items() if item.rank != RANK_QUIET}
        wait = state.told_at is not None and self._clock() - state.told_at < _TELL_SECONDS
        if not wait and not loud <= state.told:
            state.told |= loud
            state.told_at = self._clock()
            self._events.append((WORD_NEW, state.cage.path))

    def wants_you(self) -> bool:
        """系統匣圖示要不要有記號。"""
        with self._lock:
            return bool(self._unseen) or any(
                item.rank != RANK_QUIET
                for state in self._states.values()
                for item in (*state.pending.values(), *state.gone.values())
            )

    def word(self, path: str) -> str | None:
        """名單那一列要先寫什麼；沒事是 None。"""
        if any(cage.state == CLOSING and cage.path == path for cage in self._grants.cages()):
            return WORD_TIDYING
        with self._lock:
            state = self._state_at(path)
            if path in self._stopped or state is None:
                return WORD_STOPPED if path in self._stopped else None
            if state.pending or state.gone:
                return WORD_NEW
            return WORD_FILLING if state.entries > NEARLY_FULL else None

    def why_stopped(self, path: str) -> tuple[str, str] | None:
        """給人看停用的原因（代碼, 相對路徑）；看過就不再有記號。"""
        with self._lock:
            self._unseen.discard(path)
            return self._stopped.get(path)

    def finding(self, path: str) -> Finding | None:
        """這個位置要你看的；沒有是 None。"""
        with self._lock:
            state = self._state_at(path)
            if state is None or not (state.pending or state.gone):
                return None
            kinds: dict[str, list[AutoRunItem]] = {NEW: [], CHANGED: [], OPENED: []}
            for key, item in state.pending.items():
                kinds[OPENED if item.opened else CHANGED if key in state.known else NEW].append(
                    item
                )
            kinds = {kind: shown_items(items) for kind, items in kinds.items()}
            hidden = len(state.pending) - sum(map(len, kinds.values()))
            kinds[GONE] = list(state.gone.values())
            return Finding(state.cage, kinds, state.unnamed, hidden)

    def accept(self, finding: Finding) -> bool:
        """人按了「看過了」：只有畫面上的算。已經拿掉或重新開放過的不算，回 False。"""
        # 不見的不進基準，沒列完的也按得掉
        gone = {item.mark: item.sha256 for item in finding.kinds[GONE]}
        seen = accepted(i for kind, items in finding.kinds.items() if kind != GONE for i in items)
        if not self._grants.accept_baseline(finding.cage, seen):
            return False
        with self._lock:
            state = self._state_at(finding.cage.path)
            if state is not None and state.cage == finding.cage:
                state.known |= seen.keys()
                # 視窗開著的時候又變了的、又不見了的，還沒看過
                state.pending = _without(state.pending, seen)
                state.gone = _without(state.gone, seen | gone)
                state.unnamed -= finding.unnamed
                state.told &= state.pending.keys()
                state.told_at = None
        return True

    def _state_at(self, path: str) -> _State | None:
        return next((one for one in self._states.values() if one.cage.path == path), None)


def _without(items: dict[_Key, AutoRunItem], seen: dict[_Key, str]) -> dict[_Key, AutoRunItem]:
    return {key: item for key, item in items.items() if seen.get(key) != item.sha256}


class DriveWatch:
    """記不住權限的磁碟（FAT、exFAT）：籠子的權限擋不住，租約開著時各提醒一次。"""

    def __init__(
        self,
        *,
        look: Callable[[], list[str]],
        clock: Callable[[], float],
        spawn: Callable[[Callable[[], None]], None],
    ) -> None:
        """``look`` 回現在有哪幾個，會讀磁碟，在背景叫。"""
        self._look, self._clock, self._spawn = look, clock, spawn
        self._next_at, self._working = 0.0, False
        self._found: list[str] = []
        self._told: list[str] = []

    def tick(self, *, leased: bool) -> list[str]:
        """主視窗每一輪叫；回現在要提醒的磁碟。拔掉的忘掉，再插會再說。"""
        if not leased:
            self._found, self._next_at = [], 0.0
        elif not self._working and self._clock() >= self._next_at:
            self._next_at, self._working = self._clock() + _DRIVES_SECONDS, True
            try:
                self._spawn(self._work)
            except RuntimeError:
                self._working = False
        # 只讀一次：背景隨時會換掉它
        found, told = self._found, self._told
        self._told = found
        return [drive for drive in found if drive not in told]

    def _work(self) -> None:
        found, _problem = tried(self._look)
        self._found, self._working = found or [], False
